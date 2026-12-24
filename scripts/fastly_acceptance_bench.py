#!/usr/bin/env python3
"""Reproducible acceptance benchmark & profiler for FastlyLocalyAi (RustingStrata + MFlashKV).

Measures:
- Real filled multi-needle context lengths: 32K, 128K, 512K, 1M
- Cold & warm runs with N repeats (reports median, worst/min, best/max)
- Exact server-reported prefill tok/s, decode tok/s, FASTLY_PROF phase breakdown
- GPU VRAM (nvidia-smi), CPU process RSS (WorkingSet), NTFS sparse file size, SSD I/O
- Needle-in-haystack accuracy (early / mid / late + decoy rejection)
- Russian prose, English prose, long generation, multi-turn dialogue, PC 12-cmd batch
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

WORKSPACE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKSPACE / "scripts"))
from fastly_bench import (  # noqa: E402
    DEFAULT_DLL,
    DEFAULT_EXE,
    GENRE_PROMPTS,
    NVRTC_DLL,
    WEIGHTS_SHARD1,
    get_compressed_file_size,
    get_free_port,
    make_multi_needle_prompt,
    nvidia_smi_mem,
    stream_chat,
    wait_for_server,
)

# Approximate words per target context length for make_multi_needle_prompt (~1.72 tok/word for r000000 + vocab).
# Calibrated from real b6 log: 300K words -> ~523,615 tokens (~1.745 tok/word).
CTX_WORDS = {
    "4k": 2100,
    "32k": 18500,
    "128k": 73500,
    "512k": 300000,
    "1m": 590000,
}

PC_12_MSGS = [
    {
        "role": "system",
        "content": (
            'You are Fastly Agent. Emit ONLY compact 1-line tool calls like '
            '<call>{"t":"desktop_uia_inspect","a":{"window_title":"App"}}</call>.'
        ),
    },
    {
        "role": "user",
        "content": (
            "On window StudioApp, emit 12 diverse <call> lines in exact order: "
            "1) desktop_window_manage resize 1280x720 at (40,40), "
            "2) desktop_uia_inspect StudioApp, "
            "3) desktop_scroll_until query=btnExport max_scrolls=6 delta=-360 direction=vertical, "
            "4) desktop_drag from (300,400) to (620,400) duration_ms=250 steps=16, "
            "5) desktop_scroll_horizontal delta=360, "
            "6) desktop_key_hold keys=shift duration_ms=200 action=hold, "
            "7) desktop_visual_click color=green shape=circle moving=false, "
            "8) desktop_watch_region x=0 y=0 width=400 height=200 timeout_s=3.0 poll_ms=100 min_change_pct=1.0, "
            "9) desktop_hotkey ctrl+s, "
            "10) desktop_clipboard_get, "
            '11) shell_run command="git status", '
            "12) desktop_uia_action query=txtStatus action=read."
        ),
    },
]


def proc_rss_mb(pid: int) -> float | None:
    """Windows WorkingSetSize in MiB."""
    try:
        class PMC(ctypes.Structure):
            _fields_ = [
                ("cb", wt.DWORD),
                ("PageFaultCount", wt.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]
        h = ctypes.windll.kernel32.OpenProcess(0x0400 | 0x0010, False, pid)
        if not h:
            return None
        try:
            pmc = PMC()
            pmc.cb = ctypes.sizeof(PMC)
            if ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
                return round(pmc.WorkingSetSize / (1024 * 1024), 1)
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    except Exception:
        return None
    return None


def parse_tail_prof(log_path: Path, start_line: int) -> dict[str, Any]:
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[start_line:]
    out: dict[str, Any] = {"log_lines": len(lines)}
    for ln in reversed(lines):
        if "FASTLY_PROF " in ln and "prof" not in out:
            out["prof"] = ln.strip()
            for m in re.finditer(r"(\w+)=([\d.]+)", ln):
                k, v = m.group(1), m.group(2)
                if k in (
                    "tok", "ms", "tps", "rounds", "E", "cpu_busy_ms",
                    "gpu_wait_ms", "mtp_ms", "lru_ms", "nvme_cb_ms",
                    "miss_blks", "ssd_r_blks", "ssd_r_ms", "ssd_w_blks",
                    "l2_hit", "l2_miss", "mf_hit", "mf_miss", "mf_evict",
                ):
                    out[f"prof_{k}"] = float(v) if "." in v else int(v)
        if "done: key=" in ln and "done_line" not in out:
            out["done_line"] = ln.strip()
            md = re.search(r"decode\s+([\d.]+)\s+tok/s", ln)
            mp = re.search(r"prefill\s+([\d.]+)\s+tok/s", ln)
            mh = re.search(r"expert hit rate\s+([\d.]+)%", ln)
            mr = re.search(r"(?:MTP|speculative\s+\S+)\s+drafts accepted\s+(\d+/\d+)\s*\(([\d.]+)%\)", ln)
            out["log_decode_tps"] = float(md.group(1)) if md else 0.0
            out["log_prefill_tps"] = float(mp.group(1)) if mp else 0.0
            out["log_expert_hit_pct"] = float(mh.group(1)) if mh else 0.0
            out["log_draft_accepted"] = mr.group(1) if mr else ""
            out["log_draft_pct"] = float(mr.group(2)) if mr else 0.0
    return out


def summarize(vals: list[float]) -> dict[str, float]:
    if not vals:
        return {"n": 0, "median": 0.0, "min": 0.0, "max": 0.0}
    return {
        "n": len(vals),
        "median": round(statistics.median(vals), 2),
        "min": round(min(vals), 2),
        "max": round(max(vals), 2),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--exe", type=Path, default=DEFAULT_EXE)
    ap.add_argument("--cache-dir", type=Path, default=WORKSPACE / "scratch" / "cache_pc")
    ap.add_argument("--ctx", type=int, default=1048576)
    ap.add_argument("--kv", default="q4")
    ap.add_argument("--slots", type=int, default=4096)
    ap.add_argument("--ram-mb", type=int, default=1024)
    ap.add_argument("--vram-margin", type=int, default=640)
    ap.add_argument("--chunk", type=int, default=512)
    ap.add_argument("--threads", type=int, default=6)
    ap.add_argument("--mtp", type=int, default=2)
    ap.add_argument("--spec-type", default="ngram-mod,ngram-cache,suffix")
    ap.add_argument("--spec-draft-n-max", type=int, default=16)
    ap.add_argument("--spec-ngram-size-n", type=int, default=24)
    ap.add_argument("--lookup-static", type=Path, default=WORKSPACE / "state" / "pc_command_lookup.txt")
    ap.add_argument("--suites", default="32k,128k", help="Comma list: 4k,32k,128k,512k,1m,ru,en,longgen,dialogue,pc12")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--max-tokens", type=int, default=384)
    ap.add_argument("--extra-env", default="{}", help="JSON dict of extra env vars")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--keep-kv", action="store_true")
    ap.add_argument("--timeout", type=float, default=7200.0)
    args = ap.parse_args()

    run_dir = WORKSPACE / "scratch" / f"acc_{args.label}_{int(time.time())}"
    run_dir.mkdir(parents=True, exist_ok=True)
    kv_file = run_dir / "mflashkv_backing.bin"
    log_file = run_dir / "server.stderr.log"

    env = os.environ.copy()
    env.pop("STRATA_NO_GRAPH", None)
    env.pop("STRATA_MFLASHKV_BUFFERED", None)
    env.update({
        "LOCALAPPDATA": str(args.cache_dir),
        "STRATA_NVRTC": str(NVRTC_DLL),
        "STRATA_MFLASHKV_DLL": str(DEFAULT_DLL),
        "STRATA_MFLASHKV_PATH": str(kv_file),
        "STRATA_MFLASHKV_SLOTS": str(args.slots),
        "STRATA_MFLASHKV_RAM_MB": str(args.ram_mb),
        "STRATA_FASTLY_PROF": "1",
        "STRATA_MTP_ADAPT": "0",
        "STRATA_ADAPT_EVERY": "16",
        "STRATA_ADAPT_SWAPS": "16",
        "STRATA_SAVE_PROFILE_EVERY": "0",
        "STRATA_NO_UPDATE_CHECK": "1",
        "HF_HUB_OFFLINE": "1",
    })
    for k, v in json.loads(args.extra_env or "{}").items():
        env[str(k)] = str(v)

    port = get_free_port()
    cmd = [
        str(args.exe), "serve",
        "--model", str(WEIGHTS_SHARD1),
        "--gpu", "--backend", "cuda",
        "--ctx", str(args.ctx),
        "--kv", str(args.kv),
        "--threads", str(args.threads),
        "--chunk", str(args.chunk),
        "--mtp", str(args.mtp),
        "--vram-margin", str(args.vram_margin),
        "--cache-ram", "0",
        "--parallel", "1",
        "--temp", "0", "--top-p", "1", "--top-k", "0", "--min-p", "0",
        "--addr", f"127.0.0.1:{port}",
        "--no-webui",
        "--mflashkv",
        "--prefill-cpu",
    ]
    if args.spec_type and args.spec_type != "none":
        cmd.extend([
            "--spec-type", args.spec_type,
            "--spec-draft-n-max", str(args.spec_draft_n_max),
            "--spec-ngram-size-n", str(args.spec_ngram_size_n),
        ])
        if "cache" in args.spec_type and args.lookup_static.exists():
            cmd.extend(["--lookup-cache-static", str(args.lookup_static)])

    report: dict[str, Any] = {
        "label": args.label,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S+03:00"),
        "cmd": cmd,
        "env_overrides": {
            "slots": args.slots,
            "ram_mb": args.ram_mb,
            "vram_margin": args.vram_margin,
            "chunk": args.chunk,
            "spec_type": args.spec_type,
            "spec_ngram_size_n": args.spec_ngram_size_n,
            "extra": json.loads(args.extra_env or "{}"),
        },
        "gpu_before": nvidia_smi_mem(),
        "results": {},
        "raw_runs": [],
    }

    print(f"[ACC] Starting {args.label} (slots={args.slots}, ram_mb={args.ram_mb}, spec={args.spec_type}, n={args.spec_ngram_size_n})", flush=True)
    log_f = log_file.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=log_f, env=env)
    try:
        m_info = wait_for_server(port, 300.0, proc)
        model_id = str(m_info["id"])
        report["model_id"] = model_id
        report["rss_after_load_mb"] = proc_rss_mb(proc.pid)
        report["gpu_after_load"] = nvidia_smi_mem()

        def run_one(suite_name: str, regime: str, msgs: list[dict[str, str]], max_tok: int, expected: dict | None = None) -> dict[str, Any]:
            n_lines_before = len(log_file.read_text(encoding="utf-8", errors="replace").splitlines())
            r = stream_chat(port, model_id, msgs, max_tokens=max_tok, timeout=args.timeout)
            prof = parse_tail_prof(log_file, n_lines_before)
            rss = proc_rss_mb(proc.pid)
            gpu = nvidia_smi_mem()
            ssd_bytes = get_compressed_file_size(kv_file)
            needle_ok = None
            decoy_clean = None
            if expected is not None:
                txt = r["text"]
                needle_ok = all(expected[k] in txt for k in ("early_val", "mid_val", "late_val"))
                decoy_clean = not any(d in txt for d in expected["decoys"])
            rec = {
                "suite": suite_name,
                "regime": regime,
                "pt": r["prompt_tokens"],
                "cached": r["cached_tokens"],
                "ct": r["completion_tokens"],
                "finish": r["finish"],
                "prefill_tps": r["prefill_tps"],
                "decode_tps": r["decode_tps"],
                "ttft_s": r["ttft_s"],
                "wall_s": r["wall_s"],
                "p95_gap_ms": r["p95_chunk_gap_ms"],
                "rss_mb": rss,
                "vram_used_mib": gpu["used_mib"] if gpu else None,
                "ssd_disk_gb": round(ssd_bytes / (1024**3), 3) if ssd_bytes is not None else None,
                "needle_ok": needle_ok,
                "decoy_clean": decoy_clean,
                "sha256_prefix": r["text_sha256"][:12],
                **prof,
            }
            if suite_name == "pc12":
                sys.path.insert(0, str(WORKSPACE / "agent"))
                from fastly_agent.llm import parse_compact_calls
                _, parsed = parse_compact_calls(r["text"])
                rec["pc12_parsed"] = len(parsed)
            report["raw_runs"].append(rec)
            print(
                f"  [{suite_name}/{regime}] pt={rec['pt']} cached={rec['cached']} ct={rec['ct']} "
                f"pp={rec['prefill_tps']:.1f} tg={rec['decode_tps']:.2f} "
                f"hit={rec.get('log_expert_hit_pct', 0):.1f}% dr={rec.get('log_draft_pct', 0):.1f}% "
                f"rss={rss}MB ssd={rec['ssd_disk_gb']}GB "
                f"needle={needle_ok} l2={rec.get('prof_l2_hit', '-')}/{rec.get('prof_l2_miss', '-')} "
                f"ssd_r={rec.get('prof_ssd_r_blks', '-')}",
                flush=True,
            )
            return rec

        suites = [s.strip().lower() for s in args.suites.split(",") if s.strip()]
        for su in suites:
            if su in CTX_WORDS:
                prompt_text, exp = make_multi_needle_prompt(CTX_WORDS[su], seed=713)
                msgs = [{"role": "user", "content": prompt_text}]
                cold_rec = run_one(su, "cold", msgs, args.max_tokens, expected=exp)
                warm_recs = [run_one(su, f"warm_{i}", msgs, args.max_tokens, expected=exp) for i in range(1, args.repeats + 1)]
                report["results"][su] = {
                    "pt": cold_rec["pt"],
                    "cold_prefill_tps": cold_rec["prefill_tps"],
                    "cold_decode_tps": cold_rec["decode_tps"],
                    "cold_needle_ok": cold_rec["needle_ok"],
                    "warm_decode": summarize([x["decode_tps"] for x in warm_recs]),
                    "warm_ttft_s": summarize([x["ttft_s"] or 0.0 for x in warm_recs]),
                    "warm_p95_gap_ms": summarize([x["p95_gap_ms"] or 0.0 for x in warm_recs]),
                    "warm_needle_all_ok": all(bool(x["needle_ok"]) for x in warm_recs),
                    "ssd_disk_gb": warm_recs[-1]["ssd_disk_gb"] if warm_recs else cold_rec["ssd_disk_gb"],
                }
            elif su == "ru":
                msgs = [{"role": "user", "content": GENRE_PROMPTS["ru_dialogue"]}]
                cold_rec = run_one("ru", "cold", msgs, args.max_tokens)
                warm_recs = [run_one("ru", f"warm_{i}", msgs, args.max_tokens) for i in range(1, args.repeats + 1)]
                report["results"]["ru"] = {
                    "cold_decode_tps": cold_rec["decode_tps"],
                    "warm_decode": summarize([x["decode_tps"] for x in warm_recs]),
                }
            elif su == "en":
                msgs = [{"role": "user", "content": GENRE_PROMPTS["python_code"]}]
                cold_rec = run_one("en", "cold", msgs, args.max_tokens)
                warm_recs = [run_one("en", f"warm_{i}", msgs, args.max_tokens) for i in range(1, args.repeats + 1)]
                report["results"]["en"] = {
                    "cold_decode_tps": cold_rec["decode_tps"],
                    "warm_decode": summarize([x["decode_tps"] for x in warm_recs]),
                }
            elif su == "longgen":
                msgs = [{"role": "user", "content": GENRE_PROMPTS["python_code"]}]
                recs = [run_one("longgen", f"r{i}", msgs, 1536) for i in range(1, max(2, args.repeats) + 1)]
                report["results"]["longgen"] = {
                    "decode": summarize([x["decode_tps"] for x in recs]),
                    "ct_median": statistics.median([x["ct"] for x in recs]),
                }
            elif su == "dialogue":
                hist: list[dict[str, str]] = []
                turns = [
                    "Разбери архитектуру локального инференса с выгрузкой KV-кэша на NVMe в 5 пунктах.",
                    "Теперь сравни задержки попадания в VRAM, L2 в ОЗУ и NVMe QLC.",
                    "Какие 3 метрики важнее всего отслеживать при заполнении контекста до 1M?",
                    "Составь короткий чек-лист отладки падения скорости при длинном диалоге.",
                    "Сведи все выводы в компактную таблицу на русском языке.",
                ]
                d_recs = []
                for ti, q in enumerate(turns, 1):
                    n_before = len(log_file.read_text(encoding="utf-8", errors="replace").splitlines())
                    hist.append({"role": "user", "content": q})
                    r_raw = stream_chat(port, model_id, list(hist), max_tokens=args.max_tokens, timeout=args.timeout)
                    prof_d = parse_tail_prof(log_file, n_before)
                    d_rec = {
                        "suite": "dialogue",
                        "regime": f"turn_{ti}",
                        "pt": r_raw["prompt_tokens"],
                        "cached": r_raw["cached_tokens"],
                        "ct": r_raw["completion_tokens"],
                        "finish": r_raw["finish"],
                        "prefill_tps": r_raw["prefill_tps"],
                        "decode_tps": r_raw["decode_tps"],
                        "ttft_s": r_raw["ttft_s"],
                        "wall_s": r_raw["wall_s"],
                        "p95_gap_ms": r_raw["p95_chunk_gap_ms"],
                        "rss_mb": proc_rss_mb(proc.pid),
                        **prof_d,
                    }
                    report["raw_runs"].append(d_rec)
                    print(
                        f"  [dialogue/turn_{ti}] pt={d_rec['pt']} cached={d_rec['cached']} ct={d_rec['ct']} "
                        f"pp={d_rec['prefill_tps']:.1f} tg={d_rec['decode_tps']:.2f}",
                        flush=True,
                    )
                    d_recs.append(d_rec)
                    hist.append({"role": "assistant", "content": r_raw["text"]})
                report["results"]["dialogue"] = {
                    "decode": summarize([x["decode_tps"] for x in d_recs]),
                    "cached_last": d_recs[-1]["cached"],
                }
            elif su == "pc12":
                cold_rec = run_one("pc12", "cold", PC_12_MSGS, 512)
                warm_recs = [run_one("pc12", f"warm_{i}", PC_12_MSGS, 512) for i in range(1, args.repeats + 1)]
                report["results"]["pc12"] = {
                    "cold_decode_tps": cold_rec["decode_tps"],
                    "cold_parsed": cold_rec.get("pc12_parsed", 0),
                    "warm_decode": summarize([x["decode_tps"] for x in warm_recs]),
                    "warm_parsed_all12": all(x.get("pc12_parsed", 0) == 12 for x in warm_recs),
                }
        # Save exact stderr log path
        report["stderr_log"] = str(log_file)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        log_f.close()
        if not args.keep_kv and kv_file.exists():
            try:
                kv_file.unlink()
            except OSError:
                pass

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[ACC] SAVED: {args.out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Reproducible Fastly local benchmark & verification harness.

Runs ONE isolated RustingStrata server process per experiment against the
read-only Qwen4-35B-A3B UD-IQ4_XS shards, enforces loopback-only access,
measures real server-reported prefill/decode timings and accepted tokens,
checks multi-needle retrieval exactness, NTFS physical sparse file size,
GPU VRAM / WDDM stats, and appends structured records to state/EXPERIMENTS.jsonl.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import http.client
import json
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

WORKSPACE = Path(r"c:\Users\Yrik2\Downloads\YMI\Fastlylocalai")
WEIGHTS_SHARD1 = Path(
    r"C:\Users\Yrik2\Documents\Codex\2026-12-06\04-12-2026-8-56-qwen4\outputs\Qwen4-Heretic\weights"
    r"\Qwen4-35B-A3B-Uncensored-Heretic-v2-UD-IQ4_XS-00001-of-00002.gguf"
)
ADAPTER_PATH = Path(
    r"C:\Users\Yrik2\Documents\Codex\2026-12-06\04-12-2026-8-56-qwen4\outputs\Qwen4-Heretic\adapters"
    r"\Looped-Qwen4-35B-A3B\ckpt_best.safetensors"
)
SEED_PROFILE = Path(
    r"C:\Users\Yrik2\AppData\Local\rusting_strata\profile-qwen4exp-40x256-912.f32"
)
NVRTC_DLL = Path(
    r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v13.4\bin\x64\nvrtc64_130_0.dll"
)
DEFAULT_EXE = WORKSPACE / "engine" / "target" / "release" / "rustingstrata.exe"
DEFAULT_DLL = (
    WORKSPACE / "engine" / "mflashkv-wincuda" / "build" / "win_cuda" / "mflashkv_wincuda.dll"
)
EXPERIMENTS_LOG = WORKSPACE / "state" / "EXPERIMENTS.jsonl"
SCRATCH_ROOT = WORKSPACE / "scratch"

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def strip_ansi(s: str) -> str:
    return ANSI_RE.sub("", s)


def get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def get_compressed_file_size(path: Path) -> int | None:
    """Windows NTFS actual on-disk bytes for a sparse file."""
    if not path.exists():
        return None
    high = ctypes.c_ulong(0)
    low = ctypes.windll.kernel32.GetCompressedFileSizeW(str(path), ctypes.byref(high))
    if low == 0xFFFFFFFF:
        err = ctypes.windll.kernel32.GetLastError()
        if err != 0:
            return None
    return (int(high.value) << 32) | int(low)


def nvidia_smi_mem() -> dict[str, int] | None:
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.used,memory.free,memory.total,temperature.gpu,power.draw",
             "--format=csv,noheader,nounits"],
            text=True,
            timeout=5,
        ).strip()
        parts = [p.strip() for p in out.split(",")]
        return {
            "used_mib": int(parts[0]),
            "free_mib": int(parts[1]),
            "total_mib": int(parts[2]),
            "temp_c": int(parts[3]),
            "power_w": float(parts[4]),
        }
    except Exception:
        return None


def make_multi_needle_prompt(target_words: int, seed: int = 713) -> tuple[str, dict[str, str]]:
    """Generate a deterministic multi-needle corpus with distractors.

    Places 3 unique verified facts at ~5% (early), ~50% (middle), and ~95% (late),
    plus decoy similar records. Approximate tokens ~= 1.25 * words for this vocab.
    """
    vocab = (
        "alpha bravo cedar delta ember flint grove harbor iron jade kelp lumen "
        "maple north opal pine quartz river stone timber umber valve willow xen "
        "yard zinc amber brick clock drift echo forge glass hinge index jewel "
        "knot lamp mint node orbit prism relay scale trail vault wheel zone"
    ).split()
    rng = random.Random(seed)
    c1 = str(rng.randint(11111, 99999))
    c2 = str(rng.randint(11111, 99999))
    c3 = str(rng.randint(11111, 99999))
    decoy1 = str(rng.randint(11111, 99999))
    decoy2 = str(rng.randint(11111, 99999))
    tag_early = f"LOT-{rng.randint(100,999)}"
    tag_mid = f"LOT-{rng.randint(100,999)}"
    tag_late = f"LOT-{rng.randint(100,999)}"

    def filler(n_words: int) -> str:
        # Chunked generation keeps 1M-token prompt build fast (<1s)
        lines = []
        rem = n_words
        row = 0
        while rem > 0:
            take = min(rem, 16)
            words = " ".join(rng.choices(vocab, k=take))
            lines.append(f"r{row:06d} {words}")
            row += 1
            rem -= take
        return "\n".join(lines)

    w_a = max(10, int(target_words * 0.05))
    w_b = max(10, int(target_words * 0.45))
    w_c = max(10, int(target_words * 0.45))
    w_d = max(10, target_words - w_a - w_b - w_c)

    prompt = (
        "You are reading a long deployment archive. Ignore filler rows.\n"
        f"{filler(w_a)}\n"
        f"[RECORD EARLY] Verified parcel {tag_early} has vault checksum {c1}. (status=ACTIVE)\n"
        f"[RECORD DECOY] Cancelled parcel {tag_early}-OLD had checksum {decoy1}. (status=VOID)\n"
        f"{filler(w_b)}\n"
        f"[RECORD MIDDLE] Verified parcel {tag_mid} has vault checksum {c2}. (status=ACTIVE)\n"
        f"{filler(w_c)}\n"
        f"[RECORD DECOY] Cancelled parcel {tag_late}-OLD had checksum {decoy2}. (status=VOID)\n"
        f"[RECORD LATE] Verified parcel {tag_late} has vault checksum {c3}. (status=ACTIVE)\n"
        f"{filler(w_d)}\n"
        f"Question: First output exactly one line with the three ACTIVE vault checksums in order "
        f"for {tag_early}, {tag_mid}, and {tag_late} formatted as: "
        f"CHECKSUMS={tag_early}:<v1>,{tag_mid}:<v2>,{tag_late}:<v3>. "
        f"Then write a detailed technical summary (at least 300 words) explaining how to build a "
        f"crash-safe archival verification ledger with checksums, append-only logs, and compaction."
    )
    expected = {
        "early_tag": tag_early, "early_val": c1,
        "mid_tag": tag_mid, "mid_val": c2,
        "late_tag": tag_late, "late_val": c3,
        "exact_line": f"CHECKSUMS={tag_early}:{c1},{tag_mid}:{c2},{tag_late}:{c3}",
        "decoys": [decoy1, decoy2],
    }
    return prompt, expected


GENRE_PROMPTS = {
    "ru_dialogue": (
        "Объясни подробно на русском языке, как устроена иерархия памяти современного "
        "компьютера (регистры, L1/L2/L3 кэш, DDR5, PCIe, GDDR6, NVMe SSD), какие задержки "
        "и пропускные способности у каждого уровня, и почему для локальных нейросетей "
        "главным узким местом при генерации текста почти всегда становится пропускная "
        "способность памяти, а не пиковые FLOPS. Приведи конкретные примеры и практические выводы."
    ),
    "python_code": (
        "Write a complete, production-ready Python 3.12 module implementing an exact O(1) LRU "
        "cache with dirty-write tracking, generation-based pinning, batch eviction, and "
        "comprehensive unittest cases. Include type annotations and docstrings. Keep writing "
        "through all tests."
    ),
}


def wait_for_server(port: int, timeout: float = 300.0, proc: subprocess.Popen | None = None) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"Server exited early with code {proc.returncode}")
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/v1/models", headers={"Connection": "close"})
            resp = conn.getresponse()
            body = resp.read()
            conn.close()
            if resp.status == 200:
                data = json.loads(body)
                if data.get("data"):
                    return data["data"][0]
        except Exception:
            pass
        time.sleep(0.5)
    raise TimeoutError(f"Server did not become ready on port {port} within {timeout}s")


def stream_chat(
    port: int,
    model_id: str,
    messages: list[dict[str, str]],
    max_tokens: int = 384,
    temperature: float = 0.0,
    loop_passes: int = 1,
    timeout: float = 3600.0,
) -> dict[str, Any]:
    payload = {
        "model": model_id,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "top_p": 1.0,
        "top_k": 0,
        "min_p": 0.0,
        "seed": 713,
        "stream": True,
        "stream_options": {"include_usage": True},
        "loop_passes": loop_passes,
        "reasoning_effort": "off",
        "chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "off"},
    }
    body = json.dumps(payload).encode("utf-8")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    t0 = time.perf_counter()
    first_tok_t: float | None = None
    text_parts: list[str] = []
    usage: dict[str, Any] = {}
    timings: dict[str, Any] = {}
    finish: str | None = None
    error_evt: Any = None
    chunk_times: list[float] = []
    had_done = False

    try:
        conn.request(
            "POST",
            "/v1/chat/completions",
            body=body,
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "Connection": "close",
            },
        )
        resp = conn.getresponse()
        if resp.status != 200:
            err_body = resp.read().decode("utf-8", "replace")
            raise RuntimeError(f"HTTP {resp.status}: {err_body[:400]}")
        while True:
            raw = resp.readline()
            if not raw:
                break
            line = raw.rstrip(b"\r\n")
            if not line.startswith(b"data:"):
                continue
            data_str = line[5:].strip()
            if data_str == b"[DONE]":
                had_done = True
                break
            evt = json.loads(data_str)
            if "error" in evt:
                error_evt = evt["error"]
                break
            if evt.get("usage"):
                usage = evt["usage"]
            if evt.get("timings"):
                timings = evt["timings"]
            for ch in evt.get("choices", []):
                delta = ch.get("delta", {})
                txt = delta.get("content") or ""
                if txt:
                    now = time.perf_counter()
                    if first_tok_t is None:
                        first_tok_t = now
                    chunk_times.append(now)
                    text_parts.append(txt)
                if ch.get("finish_reason"):
                    finish = ch["finish_reason"]
    finally:
        conn.close()

    t_end = time.perf_counter()
    full_text = "".join(text_parts)
    if error_evt is not None:
        raise RuntimeError(f"SSE error event: {error_evt}")
    if not had_done:
        raise RuntimeError("SSE stream terminated without [DONE]")

    pt = int(usage.get("prompt_tokens", 0))
    ct = int(usage.get("completion_tokens", 0))
    cached = int(usage.get("prompt_tokens_details", {}).get("cached_tokens", 0))
    p_ms = float(timings.get("prompt_ms", 0.0))
    d_ms = float(timings.get("predicted_ms", 0.0))
    d_tps = float(timings.get("predicted_per_second", (1000.0 * ct / d_ms) if d_ms > 0 else 0.0))
    p_tps = float(timings.get("prompt_per_second", (1000.0 * (pt - cached) / p_ms) if p_ms > 0 else 0.0))

    gaps_ms = [1000.0 * (chunk_times[i] - chunk_times[i - 1]) for i in range(1, len(chunk_times))]
    p95_gap = sorted(gaps_ms)[int(0.95 * (len(gaps_ms) - 1))] if gaps_ms else None

    return {
        "prompt_tokens": pt,
        "cached_tokens": cached,
        "uncached_tokens": pt - cached,
        "completion_tokens": ct,
        "finish": finish,
        "prefill_ms": round(p_ms, 2),
        "prefill_tps": round(p_tps, 2),
        "decode_ms": round(d_ms, 2),
        "decode_tps": round(d_tps, 3),
        "ttft_s": round((first_tok_t - t0), 3) if first_tok_t else None,
        "wall_s": round(t_end - t0, 3),
        "p95_chunk_gap_ms": round(p95_gap, 2) if p95_gap is not None else None,
        "text_sha256": hashlib.sha256(full_text.encode("utf-8")).hexdigest(),
        "text_preview": full_text[:240],
        "text": full_text,
    }


def parse_server_log_summary(log_text: str) -> dict[str, Any]:
    clean = strip_ansi(log_text)
    info: dict[str, Any] = {"fastly_prof": [], "mflashkv_warnings": 0, "mflashkv_errors": 0}
    for line in clean.splitlines():
        if "GPU memory:" in line:
            info["gpu_memory_line"] = line.strip()
        if "MFlashKV:" in line and "attn layers" in line:
            info["mflashkv_layout_line"] = line.strip()
        if "QSA index pool:" in line:
            info["qsa_pool_line"] = line.strip()
        if "MFlashKV WARNING" in line:
            info["mflashkv_warnings"] += 1
        if "MFlashKV ERROR" in line or "read_pages failed" in line:
            info["mflashkv_errors"] += 1
        if "FASTLY_PROF" in line:
            info["fastly_prof"].append(line.strip())
        if "expert hit rate" in line:
            info["expert_hit_line"] = line.strip()
        if "draft" in line.lower() and "accept" in line.lower():
            info["draft_line"] = line.strip()
    return info


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--exe", type=Path, default=DEFAULT_EXE)
    ap.add_argument("--dll", type=Path, default=DEFAULT_DLL)
    ap.add_argument("--ctx", type=int, default=1048576)
    ap.add_argument("--kv", default="q4")
    ap.add_argument("--mtp", type=int, default=2)
    ap.add_argument("--threads", type=int, default=6)
    ap.add_argument("--chunk", type=int, default=512)
    ap.add_argument("--vram-margin", type=int, default=640)
    ap.add_argument("--slots", type=int, default=4096)
    ap.add_argument("--words", type=int, default=3200, help="Target prompt filler words (~1.25x words = tokens for this vocab)")
    ap.add_argument("--max-tokens", type=int, default=384)
    ap.add_argument("--prefill-cpu", action="store_true")
    ap.add_argument("--pin", action="store_true")
    ap.add_argument("--prof", type=int, default=1)
    ap.add_argument("--warm-repeat", action="store_true")
    ap.add_argument("--genres", action="store_true")
    ap.add_argument("--reuse-cache-dir", type=Path, default=None)
    ap.add_argument("--keep-backing", action="store_true")
    ap.add_argument("--backing-path", type=Path, default=None)
    ap.add_argument("--extra-env", nargs="*", default=[])
    ap.add_argument("--extra-args", nargs="*", default=[])
    ap.add_argument("--timeout", type=float, default=3600.0)
    ap.add_argument("--seed-profile", type=Path, default=SEED_PROFILE)
    ap.add_argument("--no-mflashkv", action="store_true")
    ap.add_argument("--loop-adapter", action="store_true")
    ap.add_argument("--loop-passes", type=int, default=1)
    ap.add_argument("--save-text", type=Path, default=None)
    ap.add_argument("--prompt-file", type=Path, default=None)
    ap.add_argument("--expected-line", type=str, default=None)
    args = ap.parse_args()

    # Check no stray strata processes
    stray = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "Get-Process -Name '*strata*' -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id"],
        capture_output=True, text=True,
    )
    if stray.stdout.strip():
        print(f"ERROR: existing rustingstrata process running: {stray.stdout.strip()}", file=sys.stderr)
        return 2

    run_dir = SCRATCH_ROOT / f"run_{args.label}_{int(time.time())}"
    run_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = args.reuse_cache_dir or (run_dir / "cache")
    rs_cache = cache_dir / "rusting_strata"
    rs_cache.mkdir(parents=True, exist_ok=True)
    if args.seed_profile and args.seed_profile.exists():
        dst_prof = rs_cache / args.seed_profile.name
        if not dst_prof.exists():
            shutil.copy2(args.seed_profile, dst_prof)

    backing = args.backing_path or (run_dir / "mflashkv_backing.bin")
    port = get_free_port()

    cmd = [
        str(args.exe), "serve",
        "--model", str(WEIGHTS_SHARD1),
        "--gpu", "--backend", "cuda",
        "--ctx", str(args.ctx),
        "--kv", args.kv,
        "--threads", str(args.threads),
        "--chunk", str(args.chunk),
        "--mtp", str(args.mtp),
        "--vram-margin", str(args.vram_margin),
        "--cache-ram", "0",
        "--parallel", "1",
        "--temp", "0",
        "--top-p", "1",
        "--top-k", "0",
        "--min-p", "0",
        "--addr", f"127.0.0.1:{port}",
        "--no-webui",
    ]
    if not args.no_mflashkv:
        cmd.append("--mflashkv")
    if args.prefill_cpu:
        cmd.append("--prefill-cpu")
    if args.pin:
        cmd.append("--pin")
    if args.loop_adapter:
        cmd.extend(["--loop-adapter", str(ADAPTER_PATH), "--loop-passes", str(args.loop_passes)])
    cmd.extend(args.extra_args)

    env = os.environ.copy()
    env.pop("STRATA_NO_GRAPH", None)
    env["LOCALAPPDATA"] = str(cache_dir)
    env["STRATA_NVRTC"] = str(NVRTC_DLL)
    env["STRATA_MFLASHKV_DLL"] = str(args.dll)
    env["STRATA_MFLASHKV_SLOTS"] = str(args.slots)
    env["STRATA_MFLASHKV_PATH"] = str(backing)
    env["STRATA_NO_UPDATE_CHECK"] = "1"
    env["HF_HUB_OFFLINE"] = "1"
    if args.prof > 0:
        env["STRATA_FASTLY_PROF"] = str(args.prof)
    for kv in args.extra_env:
        k, v = kv.split("=", 1)
        if v == "__UNSET__":
            env.pop(k, None)
        else:
            env[k] = v

    stderr_log = run_dir / "server.stderr.log"
    stdout_log = run_dir / "server.stdout.log"

    if args.prompt_file:
        prompt_text = args.prompt_file.read_text(encoding="utf-8")
        expected = {"exact_line": args.expected_line} if args.expected_line else {}
    else:
        prompt_text, expected = make_multi_needle_prompt(args.words)

    print(f"[{args.label}] Starting server on 127.0.0.1:{port} (ctx={args.ctx}, kv={args.kv}, mtp={args.mtp}, words={args.words})...", flush=True)
    record: dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S+03:00"),
        "label": args.label,
        "exe": str(args.exe),
        "dll": str(args.dll),
        "config": {
            "ctx": args.ctx, "kv": args.kv, "mtp": args.mtp, "threads": args.threads,
            "chunk": args.chunk, "vram_margin": args.vram_margin, "slots": args.slots,
            "words": args.words, "max_tokens": args.max_tokens,
            "prefill_cpu": args.prefill_cpu, "pin": args.pin,
            "mflashkv": not args.no_mflashkv, "loop_passes": args.loop_passes,
            "extra_env": args.extra_env, "extra_args": args.extra_args,
        },
        "gpu_before": nvidia_smi_mem(),
        "runs": [],
    }

    with stdout_log.open("wb") as f_out, stderr_log.open("wb") as f_err:
        proc = subprocess.Popen(cmd, stdout=f_out, stderr=f_err, env=env)
        try:
            model_info = wait_for_server(port, timeout=420.0, proc=proc)
            model_id = model_info["id"]
            record["model_id"] = model_id
            record["advertised_ctx"] = model_info.get("meta", {}).get("n_ctx")
            print(f"[{args.label}] Server ready: {model_id} (n_ctx={record['advertised_ctx']})", flush=True)

            # Cold request
            r1 = stream_chat(port, model_id, [{"role": "user", "content": prompt_text}],
                             max_tokens=args.max_tokens, loop_passes=args.loop_passes, timeout=args.timeout)
            if args.save_text:
                args.save_text.write_text(r1["text"], encoding="utf-8")
            exact_ok = None
            if expected.get("exact_line"):
                exact_ok = expected["exact_line"] in r1["text"]
            elif expected.get("early_val"):
                exact_ok = all(expected[k] in r1["text"] for k in ("early_val", "mid_val", "late_val"))
            r1_clean = {k: v for k, v in r1.items() if k != "text"}
            r1_clean["regime"] = "cold"
            r1_clean["needle_ok"] = exact_ok
            r1_clean["sparse_disk_bytes"] = get_compressed_file_size(backing)
            r1_clean["sparse_logical_bytes"] = backing.stat().st_size if backing.exists() else None
            r1_clean["gpu_after"] = nvidia_smi_mem()
            record["runs"].append(r1_clean)
            print(
                f"[{args.label}] COLD: pt={r1['prompt_tokens']} cached={r1['cached_tokens']} "
                f"ct={r1['completion_tokens']} pp={r1['prefill_tps']} t/s ({r1['prefill_ms']}ms) "
                f"tg={r1['decode_tps']} t/s ({r1['decode_ms']}ms) p95_gap={r1['p95_chunk_gap_ms']}ms "
                f"needle={exact_ok} disk={(r1_clean['sparse_disk_bytes'] or 0)/1048576:.1f}MiB",
                flush=True,
            )

            # Warm repeat (same exact prefix -> tests sustained decode with warm KV cache!)
            if args.warm_repeat:
                r2 = stream_chat(port, model_id, [{"role": "user", "content": prompt_text}],
                                 max_tokens=args.max_tokens, loop_passes=args.loop_passes, timeout=args.timeout)
                r2_clean = {k: v for k, v in r2.items() if k != "text"}
                r2_clean["regime"] = "warm_same_prefix"
                r2_clean["parity_with_cold"] = (r2["text_sha256"] == r1["text_sha256"])
                r2_clean["gpu_after"] = nvidia_smi_mem()
                record["runs"].append(r2_clean)
                print(
                    f"[{args.label}] WARM: pt={r2['prompt_tokens']} cached={r2['cached_tokens']} "
                    f"ct={r2['completion_tokens']} pp_ms={r2['prefill_ms']}ms "
                    f"tg={r2['decode_tps']} t/s ({r2['decode_ms']}ms) parity={r2_clean['parity_with_cold']}",
                    flush=True,
                )

            # Follow-up genre turns inside the same filled context (sequential turns preserve DeltaNet/KV prefix cache!).
            if args.genres:
                conv = [
                    {"role": "user", "content": prompt_text},
                    {"role": "assistant", "content": r1["text"]},
                ]
                for gname, gprompt in GENRE_PROMPTS.items():
                    conv.append({"role": "user", "content": gprompt})
                    rg = stream_chat(port, model_id, conv, max_tokens=args.max_tokens,
                                     loop_passes=args.loop_passes, timeout=args.timeout)
                    conv.append({"role": "assistant", "content": rg["text"]})
                    rg_clean = {k: v for k, v in rg.items() if k != "text"}
                    rg_clean["regime"] = f"followup_{gname}"
                    rg_clean["gpu_after"] = nvidia_smi_mem()
                    record["runs"].append(rg_clean)
                    print(
                        f"[{args.label}] {gname.upper()}: pt={rg['prompt_tokens']} cached={rg['cached_tokens']} "
                        f"ct={rg['completion_tokens']} tg={rg['decode_tps']} t/s ({rg['decode_ms']}ms)",
                        flush=True,
                    )
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=15)
            except Exception:
                proc.kill()
                proc.wait(timeout=5)

    log_text = stderr_log.read_text(encoding="utf-8", errors="replace")
    log_summary = parse_server_log_summary(log_text)
    record["server_log"] = log_summary
    for k in ("gpu_memory_line", "qsa_pool_line", "mflashkv_layout_line"):
        if k in log_summary:
            print(f"  {log_summary[k]}")
    for line in log_summary.get("fastly_prof", []):
        print(f"  {line}")
    if log_summary.get("mflashkv_warnings") or log_summary.get("mflashkv_errors"):
        print(f"  WARNING: mflashkv_warnings={log_summary['mflashkv_warnings']} errors={log_summary['mflashkv_errors']}")

    with EXPERIMENTS_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")

    if not args.keep_backing and args.backing_path is None and backing.exists():
        backing.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

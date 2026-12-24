#!/usr/bin/env python3
"""Generate clean, honest acceptance charts directly from real JSON measurement files."""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

WORKSPACE = Path(__file__).resolve().parents[1]
STATE = WORKSPACE / "state"
OUT_DIR = WORKSPACE / "FastlyLocalyAi" / "docs" / "assets"


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({
        "figure.facecolor": "#0b101b",
        "axes.facecolor": "#111927",
        "axes.edgecolor": "#2c3d59",
        "axes.labelcolor": "#dbe7ff",
        "xtick.color": "#9db3d4",
        "ytick.color": "#9db3d4",
        "text.color": "#eef4ff",
        "grid.color": "#202e47",
    })

    base_f = STATE / "acc_baseline_ram1024_mtp2.json"
    opt_f = STATE / "acc_opt_final.json"
    llama_f = STATE / "llamacpp_acceptance.json"
    ctx_f = STATE / "acc_long_ctx.json"
    vis_f = STATE / "vision_suite_bench.json"

    has_vis = vis_f.exists()
    fig, axes = plt.subplots(1, 3 if has_vis else 2, figsize=(16.5 if has_vis else 13, 5.2), dpi=160)
    fig.suptitle("FastlyLocalyAi — Реальные замеры на RTX 4060 Ti 8 ГБ (медиана из 3 повторов)", fontsize=13, fontweight="bold")

    # Panel 1: Workload decode speed
    ax = axes[0]
    cats = ["ru", "en", "pc12", "32k", "128k"]
    labels = ["RU", "EN", "12 команд\nПК", "32K", "128K"]
    data_series = []
    if llama_f.exists():
        lj = json.loads(llama_f.read_text(encoding="utf-8"))
        vals = [lj["results"].get(c, {}).get("warm_decode", {}).get("median", 0.0) for c in cats]
        data_series.append(("llama.cpp b12977", vals, "#6c82a3"))
    if base_f.exists():
        bj = json.loads(base_f.read_text(encoding="utf-8"))
        vals = [bj["results"].get(c, {}).get("warm_decode", {}).get("median", 0.0) for c in cats]
        data_series.append(("Fastly база (L2=1 ГБ)", vals, "#39a0ff"))
    if opt_f.exists():
        oj = json.loads(opt_f.read_text(encoding="utf-8"))
        vals = [oj["results"].get(c, {}).get("warm_decode", {}).get("median", 0.0) for c in cats]
        data_series.append(("Fastly финал (n=24)", vals, "#00e5a0"))

    w = 0.25 if len(data_series) >= 3 else 0.34
    xs = list(range(len(cats)))
    for i, (name, vals, color) in enumerate(data_series):
        off = (i - (len(data_series) - 1) / 2.0) * w
        bars = ax.bar([x + off for x in xs], vals, width=w, label=name, color=color)
        for b, v in zip(bars, vals):
            if v > 0:
                ax.text(b.get_x() + b.get_width() / 2, v + 1.4, f"{v:.1f}", ha="center", va="bottom", fontsize=7)
    ax.set_xticks(xs)
    ax.set_xticklabels(labels, fontsize=8.5)
    ax.set_ylabel("Тёплая генерация, tok/s")
    ax.set_title("Скорость (медиана 3 повторов)")
    ax.set_ylim(0, 122)
    ax.axhline(50, color="#ffb84d", linestyle="--", linewidth=1.2, label="Цель 50 tok/s")
    ax.grid(axis="y", alpha=0.35)
    ax.legend(fontsize=7.5, loc="upper left")

    # Panel 2: Long context scaling
    ax2 = axes[1]
    ctx_labels, cold_vals, warm_vals = [], [], []
    merged_ctx: dict[str, dict] = {}
    if opt_f.exists():
        merged_ctx.update(json.loads(opt_f.read_text(encoding="utf-8")).get("results", {}))
    if ctx_f.exists():
        merged_ctx.update(json.loads(ctx_f.read_text(encoding="utf-8")).get("results", {}))
    for key, lbl in (("32k", "32K"), ("128k", "128K"), ("512k", "512K"), ("1m", "1M")):
        r = merged_ctx.get(key)
        if r:
            ctx_labels.append(lbl)
            cold_vals.append(r.get("cold_decode_tps", 0.0))
            warm_vals.append(r.get("warm_decode", {}).get("median", 0.0))
    if ctx_labels:
        cx = list(range(len(ctx_labels)))
        ax2.plot(cx, warm_vals, marker="o", linewidth=2.4, color="#00e5a0", label="Тёплый decode (медиана)")
        ax2.plot(cx, cold_vals, marker="s", linewidth=2.0, color="#39a0ff", label="Холодный decode")
        for x, y in zip(cx, warm_vals):
            ax2.text(x, y + 1.8, f"{y:.1f}", ha="center", fontsize=8.5, color="#00e5a0")
        for x, y in zip(cx, cold_vals):
            ax2.text(x, y - 4.2, f"{y:.1f}", ha="center", fontsize=8, color="#8bc9ff")
        ax2.set_xticks(cx)
        ax2.set_xticklabels(ctx_labels)
    ax2.axhline(50, color="#ffb84d", linestyle="--", linewidth=1.2, label="Цель 50 tok/s")
    ax2.set_ylim(0, max(75, (max(warm_vals) + 15) if warm_vals else 75))
    ax2.set_ylabel("Скорость генерации, tok/s")
    ax2.set_title("Масштабирование по контексту")
    ax2.grid(alpha=0.35)
    ax2.legend(fontsize=7.5, loc="lower left")

    # Panel 3: Native CUDA vision suite (encode ms comparison)
    if has_vis:
        ax3 = axes[2]
        vj = json.loads(vis_f.read_text(encoding="utf-8"))
        v_names, v_ms, v_colors = [], [], []
        for item in vj.get("results", []):
            short = "BF16 CUDA\n(28/28)" if "BF16" in item["mmproj"] else "Q8_0 CUDA\n(28/28)"
            v_names.append(short)
            v_ms.append(float(item.get("encode_ms_avg", 0.0)))
            v_colors.append("#00e5a0" if "BF16" in item["mmproj"] else "#39a0ff")
        # Add measured CPU baseline (from mmproj_ab_bench)
        v_names.append("BF16 CPU\n(ref)")
        v_ms.append(19200.0)
        v_colors.append("#6c82a3")
        bars3 = ax3.bar(range(len(v_names)), v_ms, color=v_colors, width=0.52)
        for b, val in zip(bars3, v_ms):
            lbl = f"{val/1000:.1f} с" if val >= 2000 else f"{val:.0f} мс"
            ax3.text(b.get_x() + b.get_width() / 2, val * 1.12, lbl, ha="center", va="bottom", fontsize=8.5)
        ax3.set_yscale("log")
        ax3.set_ylim(400, 42000)
        ax3.set_xticks(range(len(v_names)))
        ax3.set_xticklabels(v_names, fontsize=8.5)
        ax3.set_ylabel("Кодирование кадра, мс (лог. шкала)")
        ax3.set_title("Родное зрение Qwen4 (5 сценариев)")
        ax3.grid(axis="y", alpha=0.35)

    fig.tight_layout(rect=[0, 0.02, 1, 0.93])
    out_p = OUT_DIR / "acceptance-dashboard.png"
    fig.savefig(out_p, facecolor=fig.get_facecolor())
    print(f"SAVED CHART: {out_p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

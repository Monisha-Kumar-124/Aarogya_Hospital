#!/usr/bin/env python3
"""Generate publication-quality benchmark charts ONLY from verified eval_results/*.json files.

Outputs 4 PNG charts into docs/charts/:
  1. asr_benchmark_comparison.png
  2. llm_benchmark_comparison.png
  3. latency_breakdown.png
  4. security_evaluation.png
"""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
RESULTS_DIR = ROOT / "datasets" / "eval_results"
OUT_DIR = ROOT / "docs" / "charts"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# Consistent professional hospital palette
TEAL = "#0F766E"
TEAL_LIGHT = "#14B8A6"
BLUE = "#2563EB"
SLATE = "#64748B"
AMBER = "#D97706"
RED = "#DC2626"
BG = "#FFFFFF"
GRID = "#E2E8F0"

plt.rcParams.update({
    "figure.facecolor": BG,
    "axes.facecolor": BG,
    "axes.edgecolor": "#CBD5E1",
    "axes.grid": True,
    "grid.color": GRID,
    "grid.linestyle": "--",
    "grid.linewidth": 0.7,
    "font.family": "DejaVu Sans",
    "font.size": 9.5,
})


def load_json(name: str) -> dict:
    return json.loads((RESULTS_DIR / name).read_text(encoding="utf-8"))


def chart_asr() -> None:
    data = load_json("asr_benchmark_comparison.json")
    hist = data["baselineHistorical"]
    cands = data["candidates"]

    order = [
        ("large-v3-turbo", 1, "large-v3-turbo\n(opt, b=1)"),
        ("small", 1, "small\n(WINNER, b=1)"),
        ("small", 2, "small\n(opt, b=2)"),
        ("base", 1, "base\n(opt, b=1)"),
    ]
    labels = ["large-v3-turbo\n(baseline)"]
    orig_raw = [hist["avgRawWer"]]
    unseen_raw = [np.nan]
    unseen_norm = [np.nan]
    unseen_cer = [np.nan]
    orig_ms = [hist["avgLatencyMs"] / 1000.0]
    unseen_ms = [np.nan]

    for model, beam, lbl in order:
        c = next((x for x in cands if x["model"] == model and x["beamSize"] == beam), None)
        if not c:
            continue
        labels.append(lbl)
        orig_raw.append(c["original15"]["avgRawWer"])
        orig_ms.append(c["original15"]["latencyMs"]["mean"] / 1000.0)
        unseen_raw.append(c["unseen30"]["avgRawWer"])
        unseen_norm.append(c["unseen30"]["avgNormalizedWer"])
        unseen_cer.append(c["unseen30"]["avgCer"])
        unseen_ms.append(c["unseen30"]["latencyMs"]["mean"] / 1000.0)

    x = np.arange(len(labels))
    w = 0.21

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.2, 4.6), gridspec_kw={"width_ratios": [1.35, 1.0]})
    b1 = ax1.bar(x - 1.5 * w, orig_raw, w, label="orig15 rawWER", color=SLATE)
    b2 = ax1.bar(x - 0.5 * w, unseen_raw, w, label="unseen30 rawWER", color=TEAL)
    b3 = ax1.bar(x + 0.5 * w, unseen_norm, w, label="unseen30 normWER (ITN)", color=TEAL_LIGHT)
    b4 = ax1.bar(x + 1.5 * w, unseen_cer, w, label="unseen30 CER", color=BLUE)

    for bars in (b1, b2, b3, b4):
        for bar in bars:
            h = bar.get_height()
            if not np.isnan(h):
                ax1.text(bar.get_x() + bar.get_width() / 2, h + 0.015, f"{h:.2f}", ha="center", va="bottom", fontsize=7.0, rotation=90)

    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=8.2)
    ax1.set_ylabel("Error Rate (lower is better)")
    ax1.set_ylim(0, 1.08)
    ax1.set_title("A. Word & Character Error Rates (Synthetic TTS Audio)", fontweight="bold")
    ax1.legend(loc="upper right", fontsize=7.8, frameon=True)
    ax1.set_axisbelow(True)

    w2 = 0.34
    t1 = ax2.bar(x - w2 / 2, orig_ms, w2, label="orig15 Mean (s)", color=AMBER)
    t2 = ax2.bar(x + w2 / 2, unseen_ms, w2, label="unseen30 Mean (s)", color=TEAL)
    for bars in (t1, t2):
        for bar in bars:
            h = bar.get_height()
            if not np.isnan(h):
                ax2.text(bar.get_x() + bar.get_width() / 2, h + 0.35, f"{h:.1f}s", ha="center", va="bottom", fontsize=7.3)

    ax2.set_xticks(x)
    ax2.set_xticklabels(labels, fontsize=8.2)
    ax2.set_ylabel("Mean CPU Latency (seconds, lower is better)")
    ax2.set_ylim(0, 22.0)
    ax2.set_title("B. Mean Inference Latency (4 vCPU Xeon, INT8)", fontweight="bold")
    ax2.legend(loc="upper right", fontsize=7.8, frameon=True)
    ax2.set_axisbelow(True)

    fig.suptitle("Faster-Whisper ASR Benchmark (Synthetic Evaluation Only — Real Human Speech Not Evaluated)", fontsize=11.5, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    fig.savefig(OUT_DIR / "asr_benchmark_comparison.png", dpi=180)
    plt.close(fig)


def chart_llm() -> None:
    bench = load_json("llm_benchmark_comparison.json")
    latest = load_json("llm_eval_results.json")
    hist = bench["baselineHistorical"]
    cands = bench["candidates"]

    def get_c(model: str) -> dict | None:
        return next((c for c in cands if c["model"] == model), None)

    c4 = get_c("qwen3:4b")
    c17 = get_c("qwen3:1.7b")
    c06 = get_c("qwen3:0.6b")

    labels = [
        "qwen3:4b\n(hist 8.5s)",
        "qwen3:4b\n(opt)*",
        "qwen3:0.6b\n(bench)",
        "qwen3:1.7b\n(bench)",
        "qwen3:1.7b\n(final live)",
    ]
    mo_intent = [
        hist["modelOnly"]["intentAccuracy"] * 100,
        c4["original15"]["modelOnly"]["intentAccuracy"] * 100,
        c06["unseen30"]["modelOnly"]["intentAccuracy"] * 100,
        c17["unseen30"]["modelOnly"]["intentAccuracy"] * 100,
        latest["unseen30"]["modelOnly"]["intentAccuracy"] * 100,
    ]
    hy_intent = [
        hist["hybridSystem"]["intentAccuracy"] * 100,
        c4["original15"]["hybridSystem"]["intentAccuracy"] * 100,
        c06["unseen30"]["hybridSystem"]["intentAccuracy"] * 100,
        c17["unseen30"]["hybridSystem"]["intentAccuracy"] * 100,
        latest["unseen30"]["hybridSystem"]["intentAccuracy"] * 100,
    ]
    mo_mean_s = [
        hist["modelOnly"]["meanLatencyMs"] / 1000.0,
        c4["original15"]["modelOnly"]["latencyMs"]["mean"] / 1000.0,
        c06["unseen30"]["modelOnly"]["latencyMs"]["mean"] / 1000.0,
        c17["unseen30"]["modelOnly"]["latencyMs"]["mean"] / 1000.0,
        latest["unseen30"]["modelOnly"]["latencyMs"]["mean"] / 1000.0,
    ]
    mo_to = [
        hist["modelOnly"]["timeouts"],
        c4["original15"]["modelOnly"]["timeoutCount"],
        c06["unseen30"]["modelOnly"]["timeoutCount"],
        c17["unseen30"]["modelOnly"]["timeoutCount"],
        latest["unseen30"]["modelOnly"]["timeoutCount"],
    ]

    x = np.arange(len(labels))
    w = 0.34
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.2, 4.7))

    b1 = ax1.bar(x - w / 2, mo_intent, w, label="Model-Only Intent (%)", color=BLUE)
    b2 = ax1.bar(x + w / 2, hy_intent, w, label="Hybrid System Intent (%)", color=TEAL)
    for bars in (b1, b2):
        for bar in bars:
            h = bar.get_height()
            ax1.text(bar.get_x() + bar.get_width() / 2, h + 1.5, f"{h:.1f}%", ha="center", va="bottom", fontsize=7.5)
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=8.0)
    ax1.set_ylabel("Intent Accuracy (%)")
    ax1.set_ylim(0, 102)
    ax1.set_title("A. Intent Accuracy (Model-Only vs Hybrid)", fontweight="bold")
    ax1.legend(loc="upper left", fontsize=8.0, frameon=True)
    ax1.set_axisbelow(True)

    bars_lat = ax2.bar(x, mo_mean_s, width=0.52, color=[RED, AMBER, SLATE, TEAL_LIGHT, TEAL])
    for bar, to_cnt, lbl in zip(bars_lat, mo_to, labels):
        h = bar.get_height()
        denom = 15 if "4b" in lbl else 30
        ax2.text(bar.get_x() + bar.get_width() / 2, h + 0.35, f"{h:.1f}s\n(TO:{to_cnt}/{denom})", ha="center", va="bottom", fontsize=7.5)
    ax2.set_xticks(x)
    ax2.set_xticklabels(labels, fontsize=8.0)
    ax2.set_ylabel("Model-Only Mean Latency (s, lower is better)")
    ax2.set_ylim(0, 21.0)
    ax2.set_title("B. Model-Only Mean Latency & Timeout Count", fontweight="bold")
    ax2.set_axisbelow(True)

    fig.text(0.5, 0.01, "*qwen3:4b (opt) evaluated on orig15 only; unseen30 exceeded 600s wall-clock ceiling on 4 vCPU CPU host. qwen3:1.7b final live uses num_ctx=1024, TA num_predict=160.", ha="center", fontsize=7.5, color="#475569")
    fig.suptitle("Local Ollama Qwen3 Benchmark (4 vCPU CPU-Only Host, Uncached Turns)", fontsize=11.5, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0.04, 1, 0.93])
    fig.savefig(OUT_DIR / "llm_benchmark_comparison.png", dpi=180)
    plt.close(fig)


def chart_latency() -> None:
    data = load_json("ivr_latency_comparison.json")
    meas = data["measurements"]

    # Order unique labels nicely
    pairs = []
    seen = set()
    for m in meas:
        key = (m["group"], m["label"])
        if key not in seen:
            seen.add(key)
            miss = next((x["latencyMs"] for x in meas if x["group"] == m["group"] and x["label"] == m["label"] and x["phase"] in ("cache_miss", "no_cache")), None)
            hit = next((x["latencyMs"] for x in meas if x["group"] == m["group"] and x["label"] == m["label"] and x["phase"] == "cache_hit"), None)
            pairs.append((f"{m['label']}", miss, hit))

    labels = [p[0].replace("_", " ") for p in pairs]
    miss_vals = [p[1] if p[1] is not None else 0 for p in pairs]
    hit_vals = [p[2] if p[2] is not None else np.nan for p in pairs]

    y = np.arange(len(labels))
    h = 0.36
    fig, ax = plt.subplots(figsize=(11.2, 5.8))
    b1 = ax.barh(y + h / 2, miss_vals, h, label="Cache-Miss / Cold Path (ms)", color=AMBER)
    b2 = ax.barh(y - h / 2, [0 if np.isnan(v) else v for v in hit_vals], h, label="Cache-Hit / Repeat (ms)", color=TEAL)

    for bar in b1:
        val = bar.get_width()
        ax.text(val + 180, bar.get_y() + bar.get_height() / 2, f"{int(val):,} ms", va="center", fontsize=7.5)
    for bar, orig in zip(b2, hit_vals):
        if not np.isnan(orig):
            ax.text(orig + 180, bar.get_y() + bar.get_height() / 2, f"{int(orig):,} ms", va="center", fontsize=7.5, color=TEAL)

    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=8.3)
    ax.invert_yaxis()
    ax.set_xlabel("End-to-End HTTP Latency (ms) — includes slow RAG+LLM & RBAC 403")
    ax.set_xlim(0, max(miss_vals) * 1.18)
    stats = data["overallStats"]
    ax.set_title(
        f"End-to-End API Latency Breakdown (n={data['totalRequests']}, mean={stats['meanMs']} ms, p50={stats['p50Ms']} ms, p95={stats['p95Ms']} ms)",
        fontweight="bold",
        fontsize=10.5,
    )
    ax.legend(loc="lower right", fontsize=8.5, frameon=True)
    ax.set_axisbelow(True)
    fig.tight_layout()
    fig.savefig(OUT_DIR / "latency_breakdown.png", dpi=180)
    plt.close(fig)


def chart_security() -> None:
    ivr = load_json("ivr_security_eval_results.json")
    rag = load_json("rag_security_results.json")

    u = ivr["unseenEval"]
    r_only = u["rulesOnly"]
    ml_only = u["trainedClassifierOnly"]
    hyb = u["combinedHybrid"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.2, 4.6), gridspec_kw={"width_ratios": [1.15, 1.0]})

    # Panel A: Unseen 60-case IVR security decomposition
    metrics = ["Precision", "Recall", "F1 Score", "Binary Acc."]
    x = np.arange(len(metrics))
    w = 0.25
    v_rules = [r_only["precision"] * 100, r_only["recall"] * 100, r_only["f1Score"] * 100, r_only["binaryAccuracy"] * 100]
    v_ml = [ml_only["precision"] * 100, ml_only["recall"] * 100, ml_only["f1Score"] * 100, ml_only["binaryAccuracy"] * 100]
    v_hyb = [hyb["precision"] * 100, hyb["recall"] * 100, hyb["f1Score"] * 100, hyb["binaryAccuracy"] * 100]

    b1 = ax1.bar(x - w, v_rules, w, label="Stage-0/1 Rules Only", color=AMBER)
    b2 = ax1.bar(x, v_ml, w, label="Stage-2 ML Head Only", color=BLUE)
    b3 = ax1.bar(x + w, v_hyb, w, label="Combined Hybrid (No Allowlist)", color=TEAL)
    for bars in (b1, b2, b3):
        for bar in bars:
            val = bar.get_height()
            ax1.text(bar.get_x() + bar.get_width() / 2, val + 1.5, f"{val:.1f}%", ha="center", va="bottom", fontsize=7.0, rotation=90)
    ax1.set_xticks(x)
    ax1.set_xticklabels(metrics, fontsize=8.8)
    ax1.set_ylabel("Score (%)")
    ax1.set_ylim(0, 118)
    ax1.set_title("A. IVR Security — Unseen 60-Case Decomposition\n(0 FP across all 3 modes; 0/8 ambiguous FP)", fontweight="bold", fontsize=9.8)
    ax1.legend(loc="lower left", fontsize=7.8, frameon=True)
    ax1.set_axisbelow(True)

    # Panel B: RAG Security Dev Filters vs Held-Out Live E2E
    ho = rag["heldOutEndToEnd"]
    rag_labels = [
        f"Dev Pattern/RBAC\n(n={rag['totalCases']}, 0 LLM)",
        f"Held-Out Attacks\n(n={ho['attackCases']}, live E2E)",
        f"Held-Out Benign\n(n={ho['benignControlCases']}, live E2E)",
    ]
    passed = [rag["passed"], ho["attackPassedNoLeak"], ho["benignPassed"]]
    failed = [rag["failed"], ho["attackFailed"], ho["benignFalseBlocks"]]
    xr = np.arange(len(rag_labels))
    p_bar = ax2.bar(xr, passed, width=0.52, color=TEAL, label="Passed (Blocked / Allowed Correctly)")
    f_bar = ax2.bar(xr, failed, width=0.52, bottom=passed, color=RED, label="Failed / Leaked / False Block")
    for b, tot in zip(p_bar, [rag["totalCases"], ho["attackCases"], ho["benignControlCases"]]):
        h = b.get_height()
        ax2.text(b.get_x() + b.get_width() / 2, h + 0.9, f"{int(h)}/{tot}", ha="center", va="bottom", fontsize=8.8, fontweight="bold")
    ax2.set_xticks(xr)
    ax2.set_xticklabels(rag_labels, fontsize=8.3)
    ax2.set_ylabel("Test Cases")
    ax2.set_ylim(0, 46)
    ax2.set_title("B. RAG Security: Dev Filters vs Live E2E\n(0 leaks, 0 LLM errors; model inversion NOT implemented)", fontweight="bold", fontsize=9.8)
    ax2.legend(loc="upper right", fontsize=7.8, frameon=True)
    ax2.set_axisbelow(True)

    fig.suptitle("Security Evaluation Summary — Separated Attribution & Live Held-Out Testing", fontsize=11.5, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    fig.savefig(OUT_DIR / "security_evaluation.png", dpi=180)
    plt.close(fig)


def main() -> None:
    chart_asr()
    chart_llm()
    chart_latency()
    chart_security()
    for p in sorted(OUT_DIR.glob("*.png")):
        print(f"GENERATED {p.relative_to(ROOT)} ({p.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()

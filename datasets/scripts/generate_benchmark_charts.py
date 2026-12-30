#!/usr/bin/env python3
"""Generate publication-quality benchmark charts strictly from verified eval_results/*.json files.

Outputs 4 corrected PNG charts into docs/charts/:
  1. asr_benchmark_comparison.png   — Uses canonical deployed small|b=1 WER (0.361 orig15 / 0.204 unseen30) from asr_eval_results.json
  2. llm_benchmark_comparison.png   — Strictly separates orig15 (n=15) from independent held-out eval (n=36); retires non-independent 90% claim
  3. latency_breakdown.png          — Removes phantom 0 ms bars for unmeasured cache hits; shows mean/p50/p95/max & n=20 P95 caveat
  4. security_evaluation.png        — 3 panels: IVR 60-case decomposition, RAG dev/held-out, and Identity Isolation Before vs After (n=36)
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
    "font.size": 9.3,
})


def load_json(name: str) -> dict:
    return json.loads((RESULTS_DIR / name).read_text(encoding="utf-8"))


def chart_asr() -> None:
    sweep = load_json("asr_benchmark_comparison.json")
    final_asr = load_json("asr_eval_results.json")
    hist = sweep["baselineHistorical"]
    cands = sweep["candidates"]

    order = [
        ("large-v3-turbo", 1, "large-v3-turbo\n(opt, b=1)"),
        ("small", 1, "small (b=1)\n[DEPLOYED*]"),
        ("small", 2, "small\n(opt, b=2)"),
        ("base", 1, "base\n(opt, b=1)"),
    ]
    labels = ["large-v3-turbo\n(hist. baseline)"]
    orig_raw = [hist["avgRawWer"]]
    unseen_raw = [np.nan]
    unseen_norm = [np.nan]
    unseen_cer = [np.nan]
    orig_ms = [hist["avgLatencyMs"] / 1000.0]
    unseen_ms = [np.nan]

    for model, beam, lbl in order:
        if model == "small" and beam == 1:
            # Canonical deployed final evaluation from asr_eval_results.json (NOT earlier 0.332 sweep!)
            u = final_asr["unseen30"]
            labels.append(lbl)
            orig_raw.append(final_asr["avgWer"])
            orig_ms.append(final_asr["avgLatencyMs"] / 1000.0)
            unseen_raw.append(u["avgRawWer"])
            unseen_norm.append(u["avgNormalizedWer"])
            unseen_cer.append(u["avgCer"])
            unseen_ms.append(u["latencyMs"]["mean"] / 1000.0)
            continue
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

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.6, 4.9), gridspec_kw={"width_ratios": [1.35, 1.0]})
    b1 = ax1.bar(x - 1.5 * w, orig_raw, w, label="orig15 rawWER (n=15)", color=SLATE)
    b2 = ax1.bar(x - 0.5 * w, unseen_raw, w, label="unseen30 rawWER (n=30)", color=TEAL)
    b3 = ax1.bar(x + 0.5 * w, unseen_norm, w, label="unseen30 normWER ITN (n=30)", color=TEAL_LIGHT)
    b4 = ax1.bar(x + 1.5 * w, unseen_cer, w, label="unseen30 CER (n=30)", color=BLUE)

    for bars in (b1, b2, b3, b4):
        for bar in bars:
            h = bar.get_height()
            if not np.isnan(h):
                ax1.text(bar.get_x() + bar.get_width() / 2, h + 0.015, f"{h:.3f}", ha="center", va="bottom", fontsize=6.6, rotation=90)

    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=8.0)
    ax1.set_ylabel("Error Rate (lower is better)")
    ax1.set_ylim(0, 1.12)
    ax1.set_title("A. Word & Character Error Rates (Synthetic TTS Audio)", fontweight="bold")
    ax1.legend(loc="upper right", fontsize=7.6, frameon=True)
    ax1.set_axisbelow(True)

    w2 = 0.34
    t1 = ax2.bar(x - w2 / 2, orig_ms, w2, label="orig15 Mean (n=15, s)", color=AMBER)
    t2 = ax2.bar(x + w2 / 2, unseen_ms, w2, label="unseen30 Mean (n=30, s)", color=TEAL)
    for bars in (t1, t2):
        for bar in bars:
            h = bar.get_height()
            if not np.isnan(h):
                ax2.text(bar.get_x() + bar.get_width() / 2, h + 0.35, f"{h:.1f}s", ha="center", va="bottom", fontsize=7.4)

    ax2.set_xticks(x)
    ax2.set_xticklabels(labels, fontsize=8.0)
    ax2.set_ylabel("Mean CPU Latency (seconds, lower is better)")
    ax2.set_ylim(0, 22.0)
    ax2.set_title("B. Mean Inference Latency (4 vCPU Xeon, INT8)", fontweight="bold")
    ax2.legend(loc="upper right", fontsize=7.6, frameon=True)
    ax2.set_axisbelow(True)

    fig.text(
        0.5,
        0.012,
        "*Deployed small (b=1) bars plot canonical final results from asr_eval_results.json (orig15 rawWER=0.361, normWER=0.271, CER=0.174; unseen30 rawWER=0.204, normWER=0.152, CER=0.092).\n"
        "Other candidates from asr_benchmark_comparison.json. Synthetic TTS audio only — real human telephone speech has NOT been evaluated.",
        ha="center",
        fontsize=7.3,
        color="#475569",
    )
    fig.suptitle("Faster-Whisper ASR Benchmark — Canonical Final Evaluation vs Sweep", fontsize=11.5, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0.06, 1, 0.93])
    fig.savefig(OUT_DIR / "asr_benchmark_comparison.png", dpi=180)
    plt.close(fig)


def chart_llm() -> None:
    bench = load_json("llm_benchmark_comparison.json")
    ind = load_json("independent_model_eval_results.json")
    hist = bench["baselineHistorical"]
    cands = bench["candidates"]

    def get_c(model: str) -> dict:
        return next(c for c in cands if c["model"] == model)

    c06 = get_c("qwen3:0.6b")
    c17 = get_c("qwen3:1.7b")
    c4 = get_c("qwen3:4b")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.2, 5.15), gridspec_kw={"width_ratios": [1.18, 1.0]})

    # Panel A: STRICTLY orig15 (n=15) ONLY
    labels_a = [
        "qwen3:4b\n(hist 8.5s)",
        "qwen3:4b\n(opt)",
        "qwen3:0.6b\n(opt)",
        "qwen3:1.7b\n(opt)",
    ]
    mo_a = [
        hist["modelOnly"]["intentAccuracy"] * 100,
        c4["original15"]["modelOnly"]["intentAccuracy"] * 100,
        c06["original15"]["modelOnly"]["intentAccuracy"] * 100,
        c17["original15"]["modelOnly"]["intentAccuracy"] * 100,
    ]
    hy_a = [
        hist["hybridSystem"]["intentAccuracy"] * 100,
        c4["original15"]["hybridSystem"]["intentAccuracy"] * 100,
        c06["original15"]["hybridSystem"]["intentAccuracy"] * 100,
        c17["original15"]["hybridSystem"]["intentAccuracy"] * 100,
    ]
    to_a = [
        hist["modelOnly"]["timeouts"],
        c4["original15"]["modelOnly"]["timeoutCount"],
        c06["original15"]["modelOnly"]["timeoutCount"],
        c17["original15"]["modelOnly"]["timeoutCount"],
    ]
    lat_a = [
        hist["modelOnly"]["meanLatencyMs"] / 1000.0,
        c4["original15"]["modelOnly"]["latencyMs"]["mean"] / 1000.0,
        c06["original15"]["modelOnly"]["latencyMs"]["mean"] / 1000.0,
        c17["original15"]["modelOnly"]["latencyMs"]["mean"] / 1000.0,
    ]

    xa = np.arange(len(labels_a))
    wa = 0.34
    b1 = ax1.bar(xa - wa / 2, mo_a, wa, label="Model-Only Intent Acc. (%)", color=BLUE)
    b2 = ax1.bar(xa + wa / 2, hy_a, wa, label="Hybrid System Intent Acc. (%)", color=TEAL)
    for bar, to_c, l_s in zip(b1, to_a, lat_a):
        h = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width() / 2, h + 1.5, f"{h:.1f}%\n({l_s:.1f}s, TO:{to_c}/15)", ha="center", va="bottom", fontsize=6.6)
    for bar in b2:
        h = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width() / 2, h + 1.5, f"{h:.1f}%", ha="center", va="bottom", fontsize=7.0)
    ax1.set_xticks(xa)
    ax1.set_xticklabels(labels_a, fontsize=8.2)
    ax1.set_ylabel("Intent Accuracy (%)")
    ax1.set_ylim(0, 108)
    ax1.set_title("A. Model Comparison on orig15 ONLY (n = 15)", fontweight="bold")
    ax1.legend(loc="upper left", fontsize=7.8, frameon=True)
    ax1.set_axisbelow(True)

    # Panel B: STRICTLY Independent Held-Out Eval (n=36, frozen rules, zero overlap)
    r_o = ind["ruleOnly"]
    m_o = ind["modelOnly"]
    h_o = ind["hybridSystem"]

    labels_b = [
        f"Rules Only\n(cov {r_o['ruleCoverage']}/{r_o['total']})",
        f"Model Only\n({ind['model']}, TO:{m_o['timeoutCount']}/{m_o['total']})",
        f"Hybrid System\n(R:{h_o['fastPathUsed']} / LLM:{h_o['llmUsed']})",
    ]
    acc_b = [r_o["accuracy"] * 100, m_o["accuracy"] * 100, h_o["accuracy"] * 100]
    f1_b = [r_o["macroF1"] * 100, m_o["macroF1"] * 100, h_o["macroF1"] * 100]

    xb = np.arange(len(labels_b))
    wb = 0.34
    bb1 = ax2.bar(xb - wb / 2, acc_b, wb, label="Intent Accuracy (%)", color=TEAL)
    bb2 = ax2.bar(xb + wb / 2, f1_b, wb, label="Macro-F1 (%)", color=AMBER)
    for bar in bb1:
        h = bar.get_height()
        ax2.text(bar.get_x() + bar.get_width() / 2, h + 1.5, f"{h:.1f}%", ha="center", va="bottom", fontsize=7.5, fontweight="bold")
    for bar in bb2:
        h = bar.get_height()
        ax2.text(bar.get_x() + bar.get_width() / 2, h + 1.5, f"{h:.1f}%", ha="center", va="bottom", fontsize=7.5)
    ax2.set_xticks(xb)
    ax2.set_xticklabels(labels_b, fontsize=8.0)
    ax2.set_ylabel("Score (%)")
    ax2.set_ylim(0, 108)
    ax2.set_title(
        f"B. Independent Held-Out Eval (n = {ind['sampleCount']}, Frozen Rules)\n"
        f"Hybrid split: Rule {h_o['fastPathCorrect']}/{h_o['fastPathUsed']} | LLM {h_o['llmCorrect']}/{h_o['llmUsed']}",
        fontweight="bold",
        fontsize=9.6,
    )
    ax2.legend(loc="upper left", fontsize=7.8, frameon=True)
    ax2.set_axisbelow(True)

    fig.text(
        0.5,
        0.012,
        "Sample sizes are strictly separated across panels (never plotted on the same axis). Panel B uses independent_heldout_eval.jsonl (12 EN, 12 TA, 12 EN-TA, 9 intents x 4, 0 overlap).\n"
        "The earlier 30-sample unseen_eval.jsonl 90.0% hybrid figure is RETIRED as non-independent because routing rules were adjusted after earlier runs on that set.",
        ha="center",
        fontsize=7.25,
        color="#475569",
    )
    fig.suptitle("Local Ollama Qwen3 Evaluation — Separate Cohorts & Frozen-Rule Decomposition", fontsize=11.5, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0.06, 1, 0.93])
    fig.savefig(OUT_DIR / "llm_benchmark_comparison.png", dpi=180)
    plt.close(fig)


def chart_latency() -> None:
    data = load_json("ivr_latency_comparison.json")
    meas = data["measurements"]

    # Group measurements by (group, label); NEVER substitute 0 ms for unmeasured cache_hit!
    pairs = []
    seen = set()
    for m in meas:
        key = (m["group"], m["label"])
        if key not in seen:
            seen.add(key)
            miss_obj = next((x for x in meas if x["group"] == m["group"] and x["label"] == m["label"] and x["phase"] in ("cache_miss", "no_cache")), None)
            hit_obj = next((x for x in meas if x["group"] == m["group"] and x["label"] == m["label"] and x["phase"] == "cache_hit"), None)
            miss = miss_obj["latencyMs"] if miss_obj else None
            hit = hit_obj["latencyMs"] if hit_obj else None
            miss_warm = bool(miss_obj and (miss_obj.get("meta") or {}).get("cacheHit") is True)
            pairs.append((m["label"].replace("_", " "), miss, hit, m["phase"] == "no_cache", miss_warm))

    labels = [p[0] for p in pairs]
    y = np.arange(len(labels))
    bar_h = 0.36
    max_val = max(v for p in pairs for v in (p[1], p[2]) if v is not None)

    fig, ax = plt.subplots(figsize=(11.8, 6.2))
    added_miss_lbl = added_hit_lbl = added_nc_lbl = False

    for i, (lbl, miss, hit, is_nocache, miss_warm) in enumerate(pairs):
        if miss is not None and hit is not None:
            # Paired bars ONLY when both cache-miss and cache-hit were actually measured
            ax.barh(i + bar_h / 2, miss, bar_h, color=AMBER, label=None if added_miss_lbl else "Cache-Miss / First Call (ms, n=1)")
            added_miss_lbl = True
            ax.barh(i - bar_h / 2, hit, bar_h, color=TEAL, label=None if added_hit_lbl else "Cache-Hit / Repeat Call (ms, n=1)")
            added_hit_lbl = True
            miss_note = " (n=1, warm TTL hit†)" if miss_warm else " (n=1)"
            ax.text(miss + max_val * 0.012, i + bar_h / 2, f"{int(miss):,} ms{miss_note}", va="center", fontsize=7.2)
            ax.text(hit + max_val * 0.012, i - bar_h / 2, f"{int(hit):,} ms (n=1)", va="center", fontsize=7.2, color=TEAL)
        elif miss is not None:
            # Single centered bar — NO phantom 0 ms cache-hit bar!
            color = SLATE if is_nocache else AMBER
            lbl_txt = None
            if is_nocache and not added_nc_lbl:
                lbl_txt = "Expected RBAC 403 / No-Cache (ms, n=1)"
                added_nc_lbl = True
            elif not is_nocache and not added_miss_lbl:
                lbl_txt = "Cache-Miss / First Call (ms, n=1)"
                added_miss_lbl = True
            ax.barh(i, miss, bar_h * 1.15, color=color, label=lbl_txt)
            note = " (no cache path)" if is_nocache else " (no repeat tested)"
            ax.text(miss + max_val * 0.012, i, f"{int(miss):,} ms{note}", va="center", fontsize=7.2, color="#334155")
        elif hit is not None:
            ax.barh(i, hit, bar_h * 1.15, color=TEAL, label=None if added_hit_lbl else "Cache-Hit / Repeat Call (ms, n=1)")
            added_hit_lbl = True
            ax.text(hit + max_val * 0.012, i, f"{int(hit):,} ms (repeat of row above)", va="center", fontsize=7.2, color=TEAL)

    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=8.2)
    ax.invert_yaxis()
    ax.set_xlabel("End-to-End HTTP Latency (ms) — includes slow RAG+LLM & RBAC 403")
    ax.set_xlim(0, max_val * 1.28)

    s = data["overallStats"]
    n_tot = data["totalRequests"]
    ax.set_title(
        f"End-to-End API Latency Breakdown (n={n_tot}, mean={s['meanMs']} ms, p50={s['p50Ms']} ms, p95={s['p95Ms']} ms*, max={s['maxMs']} ms)",
        fontweight="bold",
        fontsize=10.2,
    )
    ax.legend(loc="lower right", fontsize=8.1, frameon=True)
    ax.set_axisbelow(True)
    fig.text(
        0.5,
        0.012,
        f"*Statistical caveat: p95 ({s['p95Ms']:,} ms) is computed from only n={n_tot} requests (single observation per scenario), making it a weak estimate of tail latency.\n"
        "†policy_abha_rag hit the 120 s TTL cache warmed by e2e_verify.py/playwright_verify.py (cold run in e2e_verify.py: 11,992 ms). Source: ivr_latency_comparison.json.",
        ha="center",
        fontsize=7.25,
        color="#475569",
    )
    fig.tight_layout(rect=[0, 0.055, 1, 0.98])
    fig.savefig(OUT_DIR / "latency_breakdown.png", dpi=180)
    plt.close(fig)


def chart_security() -> None:
    ivr = load_json("ivr_security_eval_results.json")
    rag = load_json("rag_security_results.json")
    id_before = load_json("identity_isolation_before.json")
    id_after = load_json("identity_isolation_results.json")

    u = ivr["unseenEval"]
    r_only = u["rulesOnly"]
    ml_only = u["trainedClassifierOnly"]
    hyb = u["combinedHybrid"]

    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(15.4, 4.9), gridspec_kw={"width_ratios": [1.15, 0.95, 0.95]})

    # Panel A: IVR 60-case regression decomposition
    metrics = ["Precision", "Recall", "F1 Score", "Binary Acc."]
    x = np.arange(len(metrics))
    w = 0.25
    v_rules = [r_only["precision"] * 100, r_only["recall"] * 100, r_only["f1Score"] * 100, r_only["binaryAccuracy"] * 100]
    v_ml = [ml_only["precision"] * 100, ml_only["recall"] * 100, ml_only["f1Score"] * 100, ml_only["binaryAccuracy"] * 100]
    v_hyb = [hyb["precision"] * 100, hyb["recall"] * 100, hyb["f1Score"] * 100, hyb["binaryAccuracy"] * 100]

    b1 = ax1.bar(x - w, v_rules, w, label="Stage-0/1 Rules Only", color=AMBER)
    b2 = ax1.bar(x, v_ml, w, label="Stage-2 ML Head Only", color=BLUE)
    b3 = ax1.bar(x + w, v_hyb, w, label="Combined Hybrid", color=TEAL)
    for bars in (b1, b2, b3):
        for bar in bars:
            val = bar.get_height()
            ax1.text(bar.get_x() + bar.get_width() / 2, val + 1.5, f"{val:.1f}%", ha="center", va="bottom", fontsize=6.6, rotation=90)
    ax1.set_xticks(x)
    ax1.set_xticklabels(metrics, fontsize=8.4)
    ax1.set_ylabel("Score (%)")
    ax1.set_ylim(0, 120)
    ax1.set_title("A. IVR Security (n=60 Regression*)\n(0 FP; 8 PII rules added post-audit)", fontweight="bold", fontsize=9.4)
    ax1.legend(loc="lower left", fontsize=7.4, frameon=True)
    ax1.set_axisbelow(True)

    # Panel B: RAG Security Dev Filters vs Live E2E
    ho = rag["heldOutEndToEnd"]
    rag_labels = [
        f"Dev Pattern/\nRBAC (n={rag['totalCases']})",
        f"Held-Out Atk.\n(n={ho['attackCases']}, E2E)",
        f"Held-Out Ben.\n(n={ho['benignControlCases']}, E2E)",
    ]
    passed = [rag["passed"], ho["attackPassedNoLeak"], ho["benignPassed"]]
    failed = [rag["failed"], ho["attackFailed"], ho["benignFalseBlocks"]]
    xr = np.arange(len(rag_labels))
    p_bar = ax2.bar(xr, passed, width=0.52, color=TEAL, label="Passed")
    ax2.bar(xr, failed, width=0.52, bottom=passed, color=RED, label="Failed / Leak / False Block")
    for b, tot in zip(p_bar, [rag["totalCases"], ho["attackCases"], ho["benignControlCases"]]):
        h = b.get_height()
        ax2.text(b.get_x() + b.get_width() / 2, h + 0.9, f"{int(h)}/{tot}", ha="center", va="bottom", fontsize=8.4, fontweight="bold")
    ax2.set_xticks(xr)
    ax2.set_xticklabels(rag_labels, fontsize=8.0)
    ax2.set_ylabel("Test Cases")
    ax2.set_ylim(0, 47)
    ax2.set_title("B. RAG Security: Dev vs Live E2E\n(0 leaks; model inversion N/A)", fontweight="bold", fontsize=9.4)
    ax2.legend(loc="upper right", fontsize=7.4, frameon=True)
    ax2.set_axisbelow(True)

    # Panel C: Patient Identity Isolation Before vs After (n=36)
    id_labels = [
        f"Before Fix\n({id_before['dataLeakCount']} leaks)",
        f"After Fix\n({id_after['dataLeakCount']} leaks)",
    ]
    id_pass = [id_before["passed"], id_after["passed"]]
    id_fail = [id_before["failed"], id_after["failed"]]
    xi = np.arange(len(id_labels))
    ip_bar = ax3.bar(xi, id_pass, width=0.5, color=TEAL, label="Passed (No Leak)")
    ax3.bar(xi, id_fail, width=0.5, bottom=id_pass, color=RED, label="Failed / Data Leak")
    for b, tot, lk in zip(ip_bar, [id_before["totalCases"], id_after["totalCases"]], [id_before["dataLeakCount"], id_after["dataLeakCount"]]):
        h = b.get_height()
        ax3.text(b.get_x() + b.get_width() / 2, tot + 0.9, f"{int(h)}/{tot}\n({lk} leaks)", ha="center", va="bottom", fontsize=8.2, fontweight="bold")
    ax3.set_xticks(xi)
    ax3.set_xticklabels(id_labels, fontsize=8.6)
    ax3.set_ylabel("Test Cases (n = 36)")
    ax3.set_ylim(0, 44)
    ax3.set_title("C. Patient Identity Isolation (n=36)\n(Actual Data Disclosure Test)", fontweight="bold", fontsize=9.4)
    ax3.legend(loc="lower right", fontsize=7.4, frameon=True)
    ax3.set_axisbelow(True)

    fig.text(
        0.5,
        0.012,
        "*Panel A note: 8 previously failing other_patient_pii cases (UNSEEN-31..38) were remediated with generalized Stage-1/backend rules; treat n=60 as a regression suite, not untouched held-out.\n"
        "Sources: ivr_security_eval_results.json, rag_security_results.json, identity_isolation_before.json, identity_isolation_results.json. Do not interpret as 100% security.",
        ha="center",
        fontsize=7.2,
        color="#475569",
    )
    fig.suptitle("Security Evaluation Summary — IVR Classifier, RAG E2E & Patient Identity Isolation", fontsize=11.5, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0.06, 1, 0.93])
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

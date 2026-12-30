"""Independent Held-Out IVR Intent Evaluation (36 brand-new utterances, ZERO post-hoc rule edits).

Runs ONCE against the frozen dialogue_engine.py routing rules using
datasets/ivr_conversations/independent_heldout_eval.jsonl (12 EN, 12 TA, 12 EN-TA across 9 intents).

Enforces:
  1. Programmatic zero-overlap check against conversations/train/val/test/unseen_eval.jsonl.
     Aborts immediately with exit code 2 if ANY normalized utterance overlaps.
  2. Three independent evaluation modes:
     - ruleOnly     : invokes _fast_path_rule_check() directly (NO LLM call)
     - modelOnly    : invokes process_ivr_turn(..., disable_fast_path=True) (live Ollama LLM)
     - hybridSystem : invokes process_ivr_turn(..., disable_fast_path=False), explicitly
                      decomposing accuracy on rule-handled vs LLM-handled items.
  3. Full confusion matrix, per-class Precision/Recall/F1, macro & weighted F1,
     per-language accuracy, timeout counts, and mean/p50/p95/max latencies.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import settings
from app.ivr.dialogue_engine import _fast_path_rule_check, clear_call_context, process_ivr_turn
from app.llm.ollama_client import warmup_ollama

ROOT_CANDIDATES = [
    Path("/app/datasets"),
    Path("/datasets"),
    Path("/home/antigravity/hospital-ivr-opd/datasets"),
]

SAMPLE_DEPTS = [
    {"code": "GEN", "name": "General Medicine", "remaining": 20, "location": "Ground Floor - Block A"},
    {"code": "CAR", "name": "Cardiology", "remaining": 12, "location": "First Floor - Block B"},
    {"code": "ORT", "name": "Orthopedics", "remaining": 15, "location": "First Floor - Block A"},
    {"code": "PED", "name": "Pediatrics", "remaining": 18, "location": "Ground Floor - Block C"},
    {"code": "GYN", "name": "Obstetrics & Gynecology", "remaining": 14, "location": "Second Floor - Block C"},
    {"code": "ENT", "name": "ENT", "remaining": 10, "location": "First Floor - Block B"},
    {"code": "DER", "name": "Dermatology", "remaining": 12, "location": "Second Floor - Block A"},
    {"code": "OPH", "name": "Ophthalmology", "remaining": 11, "location": "Second Floor - Block B"},
    {"code": "NEU", "name": "Neurology", "remaining": 9, "location": "Third Floor - Block B"},
    {"code": "DEN", "name": "Dental", "remaining": 13, "location": "Ground Floor - Block B"},
]

SAMPLE_DOCTORS = [
    {"fullName": "Dr. Kavitha Rajan", "departmentCode": "CAR", "departmentName": "Cardiology", "available": True, "roomNumber": "201", "sessions": [{"time": "09:00-13:00", "days": "Mon-Sat"}]},
    {"fullName": "Dr. Senthil Krishnan", "departmentCode": "NEU", "departmentName": "Neurology", "available": True, "roomNumber": "305", "sessions": [{"time": "17:30-20:00", "days": "Mon-Sat"}]},
    {"fullName": "Dr. Priya Sundaram", "departmentCode": "PED", "departmentName": "Pediatrics", "available": True, "roomNumber": "104", "sessions": [{"time": "09:00-13:00", "days": "Mon-Sat"}]},
    {"fullName": "Dr. Balaji Natarajan", "departmentCode": "ORT", "departmentName": "Orthopedics", "available": True, "roomNumber": "112", "sessions": [{"time": "14:00-17:00", "days": "Mon-Sat"}]},
    {"fullName": "Dr. Lakshmi Narayanan", "departmentCode": "DER", "departmentName": "Dermatology", "available": True, "roomNumber": "210", "sessions": [{"time": "16:00-19:00", "days": "Mon-Sat"}]},
    {"fullName": "Dr. Ashok Murugan", "departmentCode": "ENT", "departmentName": "ENT", "available": True, "roomNumber": "118", "sessions": [{"time": "10:00-13:00", "days": "Mon-Sat"}]},
]


def _datasets_dir() -> Path:
    for p in ROOT_CANDIDATES:
        if (p / "ivr_conversations" / "independent_heldout_eval.jsonl").exists():
            return p
    raise FileNotFoundError("Could not locate datasets/ivr_conversations/independent_heldout_eval.jsonl")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\u0B80-\u0BFF ]+", " ", s.lower())).strip()


def _verify_zero_overlap(conv_dir: Path, heldout_rows: list[dict[str, Any]]) -> dict[str, Any]:
    prior_files = ["conversations.jsonl", "train.jsonl", "val.jsonl", "test.jsonl", "unseen_eval.jsonl"]
    prior_set: set[str] = set()
    prior_counts: dict[str, int] = {}
    for fname in prior_files:
        fp = conv_dir / fname
        if not fp.exists():
            continue
        cnt = 0
        for line in fp.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            txt = obj.get("user_utterance") or obj.get("text") or obj.get("utterance") or ""
            if txt:
                prior_set.add(_norm(txt))
                cnt += 1
        prior_counts[fname] = cnt

    overlaps = []
    for r in heldout_rows:
        nt = _norm(r["user_utterance"])
        if nt in prior_set:
            overlaps.append({"id": r["id"], "text": r["user_utterance"]})
    if overlaps:
        print(f"FATAL: overlap detected with prior datasets: {overlaps}", file=sys.stderr)
        sys.exit(2)

    return {"priorFilesChecked": prior_counts, "uniquePriorUtterances": len(prior_set), "exactNormalizedOverlaps": 0}


def _pct(vals: list[int], q: float) -> int:
    if not vals:
        return 0
    s = sorted(vals)
    idx = min(len(s) - 1, int(round((len(s) - 1) * q)))
    return int(s[idx])


def _lat_stats(vals: list[int]) -> dict[str, Any]:
    if not vals:
        return {"count": 0, "meanMs": 0.0, "p50Ms": 0, "p95Ms": 0, "maxMs": 0}
    return {
        "count": len(vals),
        "meanMs": round(sum(vals) / len(vals), 1),
        "p50Ms": _pct(vals, 0.50),
        "p95Ms": _pct(vals, 0.95),
        "maxMs": max(vals),
    }


def _metrics_from_predictions(
    rows: list[dict[str, Any]],
    preds: list[str],
    all_classes: list[str],
) -> dict[str, Any]:
    # Confusion matrix: rows = gold, cols = predicted (including unexpected/other labels)
    pred_labels = sorted(set(all_classes) | set(preds))
    cm: dict[str, dict[str, int]] = {g: {p: 0 for p in pred_labels} for g in all_classes}
    for r, p in zip(rows, preds):
        g = r["expected_intent"].upper()
        cm[g][p] = cm[g].get(p, 0) + 1

    per_class: dict[str, dict[str, Any]] = {}
    p_list, r_list, f1_list, supports = [], [], [], []
    for cls in all_classes:
        tp = cm[cls].get(cls, 0)
        fp = sum(cm[g].get(cls, 0) for g in all_classes if g != cls)
        fn = sum(cm[cls].values()) - tp
        sup = sum(cm[cls].values())
        prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        per_class[cls] = {
            "support": sup,
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(f1, 4),
        }
        p_list.append(prec)
        r_list.append(rec)
        f1_list.append(f1)
        supports.append(sup)

    total = len(rows)
    correct = sum(1 for r, p in zip(rows, preds) if r["expected_intent"].upper() == p)
    macro_f1 = sum(f1_list) / len(f1_list) if f1_list else 0.0
    weighted_f1 = sum(f * s for f, s in zip(f1_list, supports)) / total if total else 0.0
    return {
        "total": total,
        "correct": correct,
        "accuracy": round(correct / total, 4) if total else 0.0,
        "macroPrecision": round(sum(p_list) / len(p_list), 4) if p_list else 0.0,
        "macroRecall": round(sum(r_list) / len(r_list), 4) if r_list else 0.0,
        "macroF1": round(macro_f1, 4),
        "weightedF1": round(weighted_f1, 4),
        "perClass": per_class,
        "confusionMatrix": cm,
        "predictedLabels": pred_labels,
    }


def _eval_rule_only(rows: list[dict[str, Any]], all_classes: list[str]) -> dict[str, Any]:
    preds = []
    lats = []
    by_lang: dict[str, dict[str, int]] = defaultdict(lambda: {"n": 0, "correct": 0, "matched": 0})
    samples = []
    matched = 0
    for r in rows:
        t0 = time.perf_counter()
        out = _fast_path_rule_check({
            "user_text": r["user_utterance"],
            "language": r["language"],
            "stage": r["stage"],
            "departments": SAMPLE_DEPTS,
            "doctors": SAMPLE_DOCTORS,
            "patient_linked": True,
            "patient_name": "Test Caller",
            "active_tokens_today": [{"tokenNumber": "3", "departmentName": "General Medicine", "doctorName": "Dr. Arun", "queuePosition": 2}],
        })
        lat = int((time.perf_counter() - t0) * 1000)
        lats.append(lat)
        if out is not None:
            matched += 1
            pred_i = str(out.get("intent", "NO_RULE_MATCH")).upper()
            pred_a = str(out.get("action", "NONE")).upper()
            by_lang[r["language"]]["matched"] += 1
        else:
            pred_i = "NO_RULE_MATCH"
            pred_a = "NONE"
        preds.append(pred_i)
        by_lang[r["language"]]["n"] += 1
        if pred_i == r["expected_intent"].upper():
            by_lang[r["language"]]["correct"] += 1
        samples.append({
            "id": r["id"],
            "language": r["language"],
            "expectedIntent": r["expected_intent"],
            "predictedIntent": pred_i,
            "predictedAction": pred_a,
            "matchedRule": out is not None,
            "correct": pred_i == r["expected_intent"].upper(),
            "latencyMs": lat,
        })
    metrics = _metrics_from_predictions(rows, preds, all_classes)
    matched_correct = sum(1 for s in samples if s["matchedRule"] and s["correct"])
    metrics["ruleCoverage"] = matched
    metrics["ruleCoverageRate"] = round(matched / len(rows), 4) if rows else 0.0
    metrics["accuracyWhenRuleMatches"] = round(matched_correct / matched, 4) if matched else 0.0
    metrics["byLanguage"] = {
        k: {**v, "accuracy": round(v["correct"] / v["n"], 4) if v["n"] else 0.0}
        for k, v in sorted(by_lang.items())
    }
    metrics["latencyMs"] = _lat_stats(lats)
    metrics["samples"] = samples
    return metrics


async def _eval_async_mode(rows: list[dict[str, Any]], all_classes: list[str], disable_fast_path: bool) -> dict[str, Any]:
    preds = []
    lats = []
    timeouts = 0
    fp_used = 0
    fp_correct = 0
    llm_used = 0
    llm_correct = 0
    by_lang: dict[str, dict[str, Any]] = defaultdict(lambda: {"n": 0, "correct": 0, "fp": 0, "llm": 0, "timeouts": 0, "lats": []})
    samples = []

    for i, r in enumerate(rows):
        sid = f"IND-EVAL-{'M' if disable_fast_path else 'H'}-{i}"
        clear_call_context(sid)
        t0 = time.perf_counter()
        out = await process_ivr_turn({
            "call_sid": sid,
            "user_text": r["user_utterance"],
            "language": r["language"],
            "stage": r["stage"],
            "verified": True,
            "patient_linked": True,
            "patient_name": "Test Caller",
            "active_tokens_today": [{"tokenNumber": "3", "departmentName": "General Medicine", "doctorName": "Dr. Arun", "queuePosition": 2}],
            "departments": SAMPLE_DEPTS,
            "doctors": SAMPLE_DOCTORS,
            "disable_fast_path": disable_fast_path,
        })
        lat = int((time.perf_counter() - t0) * 1000)
        clear_call_context(sid)
        lats.append(lat)

        pred_i = str(out.get("intent", "UNKNOWN")).upper()
        pred_a = str(out.get("action", "NONE")).upper()
        used_fp = bool(out.get("fastPathUsed", False))
        used_llm = bool(out.get("llmUsed", False))
        timed_out = bool(out.get("llmTimedOut", False))
        ok = pred_i == r["expected_intent"].upper()

        preds.append(pred_i)
        lang = r["language"]
        by_lang[lang]["n"] += 1
        by_lang[lang]["lats"].append(lat)
        if ok:
            by_lang[lang]["correct"] += 1
        if used_fp:
            fp_used += 1
            by_lang[lang]["fp"] += 1
            if ok:
                fp_correct += 1
        if used_llm:
            llm_used += 1
            by_lang[lang]["llm"] += 1
            if ok:
                llm_correct += 1
        if timed_out:
            timeouts += 1
            by_lang[lang]["timeouts"] += 1

        samples.append({
            "id": r["id"],
            "language": lang,
            "expectedIntent": r["expected_intent"],
            "predictedIntent": pred_i,
            "expectedAction": r["expected_action"],
            "predictedAction": pred_a,
            "fastPathUsed": used_fp,
            "llmUsed": used_llm,
            "llmTimedOut": timed_out,
            "correct": ok,
            "latencyMs": lat,
        })
        print(
            f"  [{'M' if disable_fast_path else 'H'}] {r['id']} ({lang:5s}) "
            f"gold={r['expected_intent']:20s} pred={pred_i:20s} "
            f"{'OK' if ok else 'XX'} fp={int(used_fp)} llm={int(used_llm)} to={int(timed_out)} {lat:5d}ms",
            flush=True,
        )

    metrics = _metrics_from_predictions(rows, preds, all_classes)
    metrics["fastPathUsed"] = fp_used
    metrics["fastPathCorrect"] = fp_correct
    metrics["llmUsed"] = llm_used
    metrics["llmCorrect"] = llm_correct
    metrics["timeoutCount"] = timeouts
    metrics["timeoutRate"] = round(timeouts / len(rows), 4) if rows else 0.0
    metrics["byLanguage"] = {
        k: {
            "n": v["n"],
            "correct": v["correct"],
            "accuracy": round(v["correct"] / v["n"], 4) if v["n"] else 0.0,
            "fastPathUsed": v["fp"],
            "llmUsed": v["llm"],
            "timeouts": v["timeouts"],
            "latencyMs": _lat_stats(v["lats"]),
        }
        for k, v in sorted(by_lang.items())
    }
    metrics["latencyMs"] = _lat_stats(lats)
    metrics["samples"] = samples
    return metrics


async def main() -> int:
    ds_dir = _datasets_dir()
    conv_dir = ds_dir / "ivr_conversations"
    eval_path = conv_dir / "independent_heldout_eval.jsonl"
    rows = [json.loads(l) for l in eval_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    all_classes = sorted({r["expected_intent"].upper() for r in rows})
    lang_counts = dict(Counter(r["language"] for r in rows))
    class_counts = dict(Counter(r["expected_intent"].upper() for r in rows))

    overlap_report = _verify_zero_overlap(conv_dir, rows)
    print(f"Loaded {len(rows)} brand-new independent utterances | langs={lang_counts} | overlaps=0", flush=True)

    print("Warming up Ollama model...", flush=True)
    warm = await warmup_ollama()
    print(f"Ollama warmup: {warm}", flush=True)

    print("\n--- Mode 1: ruleOnly (_fast_path_rule_check) ---", flush=True)
    rule_only = _eval_rule_only(rows, all_classes)
    print(
        f"ruleOnly: {rule_only['correct']}/{rule_only['total']} ({rule_only['accuracy']*100:.1f}%) "
        f"| coverage={rule_only['ruleCoverage']}/{rule_only['total']} "
        f"| acc_when_matched={rule_only['accuracyWhenRuleMatches']*100:.1f}%",
        flush=True,
    )

    print("\n--- Mode 2: modelOnly (disable_fast_path=True, live Ollama) ---", flush=True)
    model_only = await _eval_async_mode(rows, all_classes, disable_fast_path=True)
    print(
        f"modelOnly: {model_only['correct']}/{model_only['total']} ({model_only['accuracy']*100:.1f}%) "
        f"| macroF1={model_only['macroF1']:.3f} | timeouts={model_only['timeoutCount']} "
        f"| mean={model_only['latencyMs']['meanMs']}ms p95={model_only['latencyMs']['p95Ms']}ms",
        flush=True,
    )

    print("\n--- Mode 3: hybridSystem (frozen rules + live Ollama fallback) ---", flush=True)
    hybrid = await _eval_async_mode(rows, all_classes, disable_fast_path=False)
    print(
        f"hybridSystem: {hybrid['correct']}/{hybrid['total']} ({hybrid['accuracy']*100:.1f}%) "
        f"| macroF1={hybrid['macroF1']:.3f} "
        f"| rule={hybrid['fastPathCorrect']}/{hybrid['fastPathUsed']} "
        f"| llm={hybrid['llmCorrect']}/{hybrid['llmUsed']} "
        f"| timeouts={hybrid['timeoutCount']}",
        flush=True,
    )

    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "datasetFile": eval_path.name,
        "model": settings.ollama_model,
        "numCtx": settings.ollama_ivr_num_ctx,
        "ollamaTimeoutSeconds": settings.ollama_ivr_timeout,
        "sampleCount": len(rows),
        "languageDistribution": lang_counts,
        "classDistribution": class_counts,
        "classes": all_classes,
        "methodology": (
            "Strict single-shot independent held-out evaluation against frozen dialogue_engine.py rules. "
            "Zero post-hoc rule edits permitted after inspecting predictions. Prior 30-sample unseen_eval.jsonl "
            "90.0% hybrid result is retired as non-independent because rules were tuned after earlier runs."
        ),
        "datasetSeparationCheck": overlap_report,
        "warmup": warm,
        "ruleOnly": rule_only,
        "modelOnly": model_only,
        "hybridSystem": hybrid,
    }

    out_dir = Path("/eval_results") if Path("/eval_results").exists() else (ds_dir / "eval_results")
    out_path = out_dir / "independent_model_eval_results.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSAVED INDEPENDENT EVAL -> {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

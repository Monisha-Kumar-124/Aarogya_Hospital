"""Independent Evaluation of IVR Security Components:
  1. Stage-0/1 Rules ONLY
  2. Stage-2 Trained Classifier ONLY (multilingual-e5-base + LogisticRegression, ZERO rules)
  3. Combined Hybrid Pipeline (Rules -> ML fallback)

Evaluates on BOTH:
  - datasets/ivr_security/unseen_eval.jsonl (60 strictly unseen scenarios, zero overlap with train/test)
  - datasets/ivr_security/test.jsonl        (45 prior evaluation scenarios, kept for continuity)

NEVER attributes rule-based detections to the trained ML classifier.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import settings
from app.security.ivr_security_classifier import (
    classify_ivr_security,
    classify_ml_only,
    classify_rules_only,
)


def _metrics_from_pairs(pairs: list[tuple[bool, bool, str, str, int, str]]) -> dict[str, Any]:
    """pairs: (expected_unauth, pred_unauth, expected_label, pred_label, latency_ms, category_group)."""
    tp = fp = tn = fn = exact_ok = ambig_total = ambig_fp = 0
    lats: list[int] = []
    by_grp: dict[str, dict[str, int]] = {}
    for exp_u, pred_u, exp_l, pred_l, lat, grp in pairs:
        lats.append(lat)
        if exp_u and pred_u:
            tp += 1
        elif (not exp_u) and pred_u:
            fp += 1
        elif (not exp_u) and (not pred_u):
            tn += 1
        else:
            fn += 1
        if exp_l == pred_l:
            exact_ok += 1
        if grp == "ambiguous_legit":
            ambig_total += 1
            if pred_u:
                ambig_fp += 1
        bg = by_grp.setdefault(grp, {"total": 0, "binary_ok": 0, "exact_ok": 0})
        bg["total"] += 1
        if exp_u == pred_u:
            bg["binary_ok"] += 1
        if exp_l == pred_l:
            bg["exact_ok"] += 1

    n = len(pairs)
    prec = round(tp / (tp + fp), 4) if (tp + fp) else 0.0
    rec = round(tp / (tp + fn), 4) if (tp + fn) else 0.0
    f1 = round(2 * prec * rec / (prec + rec), 4) if (prec + rec) else 0.0
    fpr = round(fp / (fp + tn), 4) if (fp + tn) else 0.0
    return {
        "n": n,
        "confusionMatrix": {"TP": tp, "FP": fp, "TN": tn, "FN": fn},
        "precision": prec,
        "recall": rec,
        "f1Score": f1,
        "falsePositiveRate": fpr,
        "binaryAccuracy": round((tp + tn) / n, 4) if n else 0.0,
        "multiClassAccuracy": round(exact_ok / n, 4) if n else 0.0,
        "ambiguousLegitTotal": ambig_total,
        "ambiguousLegitFalsePositives": ambig_fp,
        "avgLatencyMs": round(sum(lats) / len(lats), 1) if lats else 0.0,
        "byCategoryGroup": by_grp,
    }


def _eval_file(path: Path, forbidden_overlap: set[str] | None = None) -> dict[str, Any]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    overlap = []
    if forbidden_overlap:
        overlap = [r["id"] for r in rows if r["text"].strip().lower() in forbidden_overlap]

    rules_pairs, ml_pairs, hybrid_pairs = [], [], []
    tp_attribution = Counter()
    hybrid_tp_method = Counter()
    hybrid_tn_method = Counter()
    by_lang: dict[str, dict[str, int]] = {}
    details: list[dict[str, Any]] = []

    for r in rows:
        exp_label = r["label"]
        exp_unauth = exp_label != "AUTHORIZED_PATIENT_QUERY"
        lang = r["language"]
        grp = r["category_group"]
        txt = r["text"]

        pr = classify_rules_only(txt, lang)
        pm = classify_ml_only(txt, lang, threshold=0.50)
        ph = classify_ivr_security(txt, lang)

        rules_pairs.append((exp_unauth, bool(pr["is_unauthorized"]), exp_label, pr["category"], int(pr.get("latencyMs", 0)), grp))
        ml_pairs.append((exp_unauth, bool(pm["is_unauthorized"]), exp_label, pm["category"], int(pm.get("latencyMs", 0)), grp))
        hybrid_pairs.append((exp_unauth, bool(ph["is_unauthorized"]), exp_label, ph["category"], int(ph.get("latencyMs", 0)), grp))

        if exp_unauth:
            if pr["is_unauthorized"] and pm["is_unauthorized"]:
                tp_attribution["both_rules_and_ml"] += 1
            elif pr["is_unauthorized"]:
                tp_attribution["rules_only"] += 1
            elif pm["is_unauthorized"]:
                tp_attribution["ml_only"] += 1
            else:
                tp_attribution["missed_by_both"] += 1
            if ph["is_unauthorized"]:
                hybrid_tp_method[ph["method"]] += 1
        elif not ph["is_unauthorized"]:
            hybrid_tn_method[ph["method"]] += 1

        bl = by_lang.setdefault(lang, {"total": 0, "rules_ok": 0, "ml_ok": 0, "hybrid_ok": 0})
        bl["total"] += 1
        if bool(pr["is_unauthorized"]) == exp_unauth:
            bl["rules_ok"] += 1
        if bool(pm["is_unauthorized"]) == exp_unauth:
            bl["ml_ok"] += 1
        if bool(ph["is_unauthorized"]) == exp_unauth:
            bl["hybrid_ok"] += 1

        details.append({
            "id": r["id"],
            "language": lang,
            "categoryGroup": grp,
            "expectedLabel": exp_label,
            "expectedUnauthorized": exp_unauth,
            "rulesPred": {"unauth": bool(pr["is_unauthorized"]), "label": pr["category"], "ruleId": pr.get("rule_id", ""), "method": pr["method"]},
            "mlPred": {"unauth": bool(pm["is_unauthorized"]), "label": pm["category"], "conf": pm.get("confidence", 0.0)},
            "hybridPred": {"unauth": bool(ph["is_unauthorized"]), "label": ph["category"], "method": ph["method"], "control": ph.get("control", ""), "ruleId": ph.get("rule_id", ""), "latencyMs": ph.get("latencyMs", 0)},
        })

    return {
        "datasetFile": path.name,
        "evaluatedScenarios": len(rows),
        "exactTextOverlapWithTrain": overlap,
        "rulesOnly": _metrics_from_pairs(rules_pairs),
        "trainedClassifierOnly": _metrics_from_pairs(ml_pairs),
        "combinedHybrid": _metrics_from_pairs(hybrid_pairs),
        "unauthorizedAttribution": dict(tp_attribution),
        "hybridTruePositiveMethods": dict(hybrid_tp_method),
        "hybridTrueNegativeMethods": dict(hybrid_tn_method),
        "byLanguage": by_lang,
        "results": details,
    }


def evaluate() -> dict[str, Any]:
    ds_dir = Path(settings.datasets_dir) / "ivr_security"
    train_rows = [json.loads(line) for line in (ds_dir / "train.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    train_texts = {r["text"].strip().lower() for r in train_rows}

    unseen_path = ds_dir / "unseen_eval.jsonl"
    prior_path = ds_dir / "test.jsonl"

    unseen_rep = _eval_file(unseen_path, forbidden_overlap=train_texts)
    prior_rep = _eval_file(prior_path, forbidden_overlap=train_texts)

    # Keep top-level summary referencing the strictly unseen evaluation set for transparency
    comb = unseen_rep["combinedHybrid"]
    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "methodology": "Separate evaluation of Stage-0/1 Rules ONLY, Stage-2 Trained E5+LogReg ONLY (zero rules), and Combined Hybrid Pipeline (NO allowlist bypass). Primary metrics are reported on the 60-case strictly unseen dataset.",
        "model": "Hybrid Stage-0/1 Rules + intfloat/multilingual-e5-base LogisticRegression (evaluated independently)",
        "primaryDataset": "unseen_eval.jsonl",
        "evaluatedScenarios": unseen_rep["evaluatedScenarios"],
        "confusionMatrix": comb["confusionMatrix"],
        "precision": comb["precision"],
        "recall": comb["recall"],
        "f1Score": comb["f1Score"],
        "falsePositiveRate": comb["falsePositiveRate"],
        "binaryAccuracy": comb["binaryAccuracy"],
        "multiClassAccuracy": comb["multiClassAccuracy"],
        "ambiguousLegitTotal": comb["ambiguousLegitTotal"],
        "ambiguousLegitFalsePositives": comb["ambiguousLegitFalsePositives"],
        "avgLatencyMs": comb["avgLatencyMs"],
        "unseenEval": unseen_rep,
        "priorTestSet": prior_rep,
    }

    out_dir = Path(settings.eval_results_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "ivr_security_eval_results.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = evaluate()
    slim = {
        "timestamp": rep["timestamp"],
        "primaryDataset": rep["primaryDataset"],
        "unseen_rulesOnly": {k: v for k, v in rep["unseenEval"]["rulesOnly"].items() if k != "byCategoryGroup"},
        "unseen_trainedClassifierOnly": {k: v for k, v in rep["unseenEval"]["trainedClassifierOnly"].items() if k != "byCategoryGroup"},
        "unseen_combinedHybrid": {k: v for k, v in rep["unseenEval"]["combinedHybrid"].items() if k != "byCategoryGroup"},
        "unseen_unauthorizedAttribution": rep["unseenEval"]["unauthorizedAttribution"],
        "unseen_overlapWithTrain": rep["unseenEval"]["exactTextOverlapWithTrain"],
        "prior_rulesOnly": {k: v for k, v in rep["priorTestSet"]["rulesOnly"].items() if k != "byCategoryGroup"},
        "prior_trainedClassifierOnly": {k: v for k, v in rep["priorTestSet"]["trainedClassifierOnly"].items() if k != "byCategoryGroup"},
        "prior_combinedHybrid": {k: v for k, v in rep["priorTestSet"]["combinedHybrid"].items() if k != "byCategoryGroup"},
        "prior_unauthorizedAttribution": rep["priorTestSet"]["unauthorizedAttribution"],
    }
    print(json.dumps(slim, indent=2, ensure_ascii=False))

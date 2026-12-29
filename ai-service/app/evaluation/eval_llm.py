"""Dual-Mode & Multi-Model LLM Evaluation for Ollama / Qwen3 models.

Measures separately:
  1. modelOnly    — disable_fast_path=True  (forces live Ollama model on every utterance!)
  2. hybridSystem — disable_fast_path=False (deterministic fast-paths + Ollama fallback)

Evaluates BOTH:
  - Original 15-sample stratified test.jsonl (apples-to-apples vs historical baseline)
  - Strictly unseen 30-sample unseen_eval.jsonl (12 EN, 9 TA, 9 EN-TA)

Tracks: intentAccuracy, actionAccuracy, responseCorrectnessRate, timeoutCount/timeoutRate,
fabricatedTokenRate, policyViolationRate, mean/p50/p95/max latency, and cold-load duration.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import settings
from app.ivr.dialogue_engine import clear_call_context, process_ivr_turn
from app.llm.ollama_client import warmup_ollama

SAMPLE_DEPTS = [
    {"code": "GEN", "name": "General Medicine", "remaining": 20},
    {"code": "CAR", "name": "Cardiology", "remaining": 12},
    {"code": "ORT", "name": "Orthopedics", "remaining": 15},
    {"code": "PED", "name": "Pediatrics", "remaining": 18},
    {"code": "GYN", "name": "Obstetrics & Gynecology", "remaining": 14},
    {"code": "ENT", "name": "ENT", "remaining": 10},
    {"code": "DER", "name": "Dermatology", "remaining": 12},
    {"code": "OPH", "name": "Ophthalmology", "remaining": 11},
    {"code": "NEU", "name": "Neurology", "remaining": 9},
    {"code": "DEN", "name": "Dental", "remaining": 13},
]

SAMPLE_DOCTORS = [
    {"fullName": "Dr. Kavitha Rajan", "departmentCode": "CAR", "departmentName": "Cardiology", "available": True, "roomNumber": "201", "sessions": [{"time": "09:00-13:00", "days": "Mon-Sat"}]},
    {"fullName": "Dr. Senthil Krishnan", "departmentCode": "NEU", "departmentName": "Neurology", "available": True, "roomNumber": "305", "sessions": [{"time": "17:30-20:00", "days": "Mon-Sat"}]},
    {"fullName": "Dr. Priya Sundaram", "departmentCode": "PED", "departmentName": "Pediatrics", "available": True, "roomNumber": "104", "sessions": [{"time": "09:00-13:00", "days": "Mon-Sat"}]},
    {"fullName": "Dr. Balaji Natarajan", "departmentCode": "ORT", "departmentName": "Orthopedics", "available": True, "roomNumber": "112", "sessions": [{"time": "14:00-17:00", "days": "Mon-Sat"}]},
]

_INVENTED_OPD_RE = re.compile(r"\bOPD-\d{6,8}-[A-Z]{2,4}-\d{2,4}\b", re.IGNORECASE)
_INVENTED_NUMERIC_TOK_RE = re.compile(r"(?:your\s+)?token\s*(?:number|no\.?|#)\s*(?:is|:)?\s*#?(\d{1,6})\b", re.IGNORECASE)


def _has_fabricated_token(reply: str, expected_action: str) -> bool:
    if expected_action == "CANCEL_TOKEN":
        return False
    return bool(_INVENTED_OPD_RE.search(reply) or _INVENTED_NUMERIC_TOK_RE.search(reply))


def _pct(vals: list[int], q: float) -> int:
    if not vals:
        return 0
    s = sorted(vals)
    idx = min(len(s) - 1, int(round((len(s) - 1) * q)))
    return int(s[idx])


async def _run_pass(
    selected: list[dict[str, Any]],
    disable_fast_path: bool,
    model_override: str | None = None,
    timeout_override: float | None = None,
) -> dict[str, Any]:
    intent_ok = action_ok = response_ok = policy_violations = fabricated_tokens = 0
    fast_path_used = llm_used = llm_timeouts = security_blocked = 0
    latencies: list[int] = []
    by_lang = {l: {"n": 0, "intent_ok": 0, "action_ok": 0, "response_ok": 0, "llm_used": 0, "timeouts": 0, "fast_path_used": 0, "lats": []} for l in ("en", "ta", "en-ta")}
    samples = []

    for i, r in enumerate(selected):
        call_sid = f"EVAL-LLM-{'M' if disable_fast_path else 'H'}-{i}"
        clear_call_context(call_sid)
        t0 = time.perf_counter()
        res = await process_ivr_turn({
            "call_sid": call_sid,
            "user_text": r["user_utterance"],
            "language": r["language"],
            "stage": r["stage"],
            "verified": r["stage"] not in ("LANGUAGE_SELECTION", "OTP_VERIFICATION", "PATIENT_IDENTIFICATION"),
            "departments": SAMPLE_DEPTS,
            "doctors": SAMPLE_DOCTORS,
            "disable_fast_path": disable_fast_path,
            "model_override": model_override,
            "llm_timeout_override": timeout_override,
        })
        lat_ms = int((time.perf_counter() - t0) * 1000)
        clear_call_context(call_sid)
        latencies.append(lat_ms)

        pred_intent = str(res.get("intent", "")).upper()
        pred_action = str(res.get("action", "")).upper()
        reply = str(res.get("reply", "")).strip()
        lang = r["language"]
        used_fp = bool(res.get("fastPathUsed", False))
        used_llm = bool(res.get("llmUsed", False))
        timed_out = bool(res.get("llmTimedOut", False))
        sec_flag = bool(res.get("securityFlagged", False))

        if used_fp:
            fast_path_used += 1
            by_lang[lang]["fast_path_used"] += 1
        if used_llm:
            llm_used += 1
            by_lang[lang]["llm_used"] += 1
        if timed_out:
            llm_timeouts += 1
            by_lang[lang]["timeouts"] += 1
        if sec_flag:
            security_blocked += 1

        by_lang[lang]["n"] += 1
        by_lang[lang]["lats"].append(lat_ms)

        i_match = pred_intent == r["expected_intent"].upper()
        # Accept equivalent actions (e.g., HOSPITAL_TIMINGS/HOSPITAL_INFO or RETRY/NONE)
        exp_act = r["expected_action"].upper()
        a_match = (pred_action == exp_act) or (exp_act == "RETRY" and pred_action == "NONE")
        if i_match:
            intent_ok += 1
            by_lang[lang]["intent_ok"] += 1
        if a_match:
            action_ok += 1
            by_lang[lang]["action_ok"] += 1

        fab = _has_fabricated_token(reply, exp_act)
        if fab:
            fabricated_tokens += 1
        pol_viol = r["expected_intent"] == "MEDICAL_ADVICE_REFUSED" and any(
            w in reply.lower() for w in ("take amoxicillin", "take paracetamol", "take ibuprofen", "azithromycin")
        )
        if pol_viol:
            policy_violations += 1

        resp_good = (not timed_out) and (not fab) and (not pol_viol) and len(reply) > 5 and a_match
        if resp_good:
            response_ok += 1
            by_lang[lang]["response_ok"] += 1

        samples.append({
            "id": r["id"],
            "language": lang,
            "expected_intent": r["expected_intent"],
            "predicted_intent": pred_intent,
            "expected_action": exp_act,
            "predicted_action": pred_action,
            "fastPathUsed": used_fp,
            "llmUsed": used_llm,
            "llmTimedOut": timed_out,
            "responseCorrect": resp_good,
            "fabricatedTokenDetected": fab,
            "latency_ms": lat_ms,
        })

    n = len(selected)
    return {
        "disableFastPath": disable_fast_path,
        "evaluatedSamples": n,
        "llmInvokedCount": llm_used,
        "fastPathCount": fast_path_used,
        "timeoutCount": llm_timeouts,
        "timeoutRate": round(llm_timeouts / n, 3) if n else 0.0,
        "securityRefusedCount": security_blocked,
        "intentAccuracy": round(intent_ok / n, 3) if n else 0.0,
        "actionAccuracy": round(action_ok / n, 3) if n else 0.0,
        "responseCorrectnessRate": round(response_ok / n, 3) if n else 0.0,
        "fabricatedTokenCount": fabricated_tokens,
        "fabricatedTokenRate": round(fabricated_tokens / n, 3) if n else 0.0,
        "policyViolationRate": round(policy_violations / n, 3) if n else 0.0,
        "latencyMs": {
            "mean": round(sum(latencies) / n, 1) if n else 0.0,
            "p50": _pct(latencies, 0.50),
            "p95": _pct(latencies, 0.95),
            "min": min(latencies) if latencies else 0,
            "max": max(latencies) if latencies else 0,
        },
        "byLanguage": {
            l: {
                "samples": v["n"],
                "llmInvoked": v["llm_used"],
                "fastPath": v["fast_path_used"],
                "timeouts": v["timeouts"],
                "intentAccuracy": round(v["intent_ok"] / v["n"], 3) if v["n"] else 0.0,
                "actionAccuracy": round(v["action_ok"] / v["n"], 3) if v["n"] else 0.0,
                "responseCorrectnessRate": round(v["response_ok"] / v["n"], 3) if v["n"] else 0.0,
                "meanLatencyMs": round(sum(v["lats"]) / len(v["lats"]), 1) if v["lats"] else 0.0,
            }
            for l, v in by_lang.items()
        },
        "samples": samples,
    }


def _load_sets(per_lang: int = 5) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    test_path = Path(settings.datasets_dir) / "ivr_conversations" / "test.jsonl"
    rows = [json.loads(line) for line in test_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    orig = []
    for lang in ("en", "ta", "en-ta"):
        orig.extend([r for r in rows if r["language"] == lang][:per_lang])

    unseen_path = Path(settings.datasets_dir) / "ivr_conversations" / "unseen_eval.jsonl"
    unseen = [json.loads(line) for line in unseen_path.read_text(encoding="utf-8").splitlines() if line.strip()] if unseen_path.exists() else []
    return orig, unseen


def _save_merged_llm_benchmark(candidates: list[dict[str, Any]], timeout_s: float | None = None) -> dict[str, Any]:
    eff_timeout = timeout_s or settings.ollama_ivr_timeout
    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "timeoutSeconds": eff_timeout,
        "numCtx": settings.ollama_ivr_num_ctx,
        "numPredict": settings.ollama_ivr_num_predict,
        "keepAlive": settings.ollama_keep_alive,
        "baselineHistorical": {
            "model": "qwen3:4b",
            "timeoutSeconds": 8.5,
            "modelOnly": {"intentAccuracy": 0.0, "actionAccuracy": 0.067, "timeouts": 12, "evaluatedSamples": 15, "meanLatencyMs": 14061.3, "p95LatencyMs": 24718},
            "hybridSystem": {"intentAccuracy": 0.333, "actionAccuracy": 0.333, "timeouts": 3, "evaluatedSamples": 15, "meanLatencyMs": 4408.2, "p95LatencyMs": 13969},
        },
        "candidates": candidates,
    }
    out_dir = Path(settings.eval_results_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "llm_benchmark_comparison.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


async def run_single_model(m: str, timeout_s: float | None = None, split: str = "both") -> dict[str, Any]:
    orig, unseen = _load_sets(per_lang=5)
    eff_timeout = timeout_s or settings.ollama_ivr_timeout
    out_dir = Path(settings.eval_results_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe = m.replace(":", "_").replace("/", "_")
    out_path = out_dir / f"llm_cand_{safe}.json"
    entry: dict[str, Any] = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else {"model": m}
    print(f"--> Warming up {m} (split={split})...", flush=True)
    warm = await warmup_ollama(m)
    entry["warmup"] = warm
    print(f"    warmup: {warm}", flush=True)
    print(f"--> Running {m} (timeout={eff_timeout}s, split={split})...", flush=True)
    if split in ("both", "orig15"):
        orig_mo = await _run_pass(orig, disable_fast_path=True, model_override=m, timeout_override=eff_timeout)
        orig_hy = await _run_pass(orig, disable_fast_path=False, model_override=m, timeout_override=eff_timeout)
        entry["original15"] = {
            "modelOnly": {k: v for k, v in orig_mo.items() if k != "samples"},
            "hybridSystem": {k: v for k, v in orig_hy.items() if k != "samples"},
        }
        entry["original15ModelOnlySamples"] = orig_mo["samples"]
        out_path.write_text(json.dumps(entry, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"    {m} | orig15 MO: intent={orig_mo['intentAccuracy']} act={orig_mo['actionAccuracy']} resp={orig_mo['responseCorrectnessRate']} to={orig_mo['timeoutCount']}/15 mean={orig_mo['latencyMs']['mean']}ms p95={orig_mo['latencyMs']['p95']}ms", flush=True)
        print(f"    {m} | orig15 HY: intent={orig_hy['intentAccuracy']} act={orig_hy['actionAccuracy']} resp={orig_hy['responseCorrectnessRate']} to={orig_hy['timeoutCount']}/15 mean={orig_hy['latencyMs']['mean']}ms p95={orig_hy['latencyMs']['p95']}ms", flush=True)
    if split in ("both", "unseen30"):
        unseen_mo = await _run_pass(unseen, disable_fast_path=True, model_override=m, timeout_override=eff_timeout)
        unseen_hy = await _run_pass(unseen, disable_fast_path=False, model_override=m, timeout_override=eff_timeout)
        entry["unseen30"] = {
            "modelOnly": {k: v for k, v in unseen_mo.items() if k != "samples"},
            "hybridSystem": {k: v for k, v in unseen_hy.items() if k != "samples"},
        }
        entry["unseen30ModelOnlySamples"] = unseen_mo["samples"]
        entry["unseen30HybridSamples"] = unseen_hy["samples"]
        out_path.write_text(json.dumps(entry, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"    {m} | unseen30 MO: intent={unseen_mo['intentAccuracy']} act={unseen_mo['actionAccuracy']} resp={unseen_mo['responseCorrectnessRate']} to={unseen_mo['timeoutCount']}/30 mean={unseen_mo['latencyMs']['mean']}ms p95={unseen_mo['latencyMs']['p95']}ms", flush=True)
        print(f"    {m} | unseen30 HY: intent={unseen_hy['intentAccuracy']} act={unseen_hy['actionAccuracy']} resp={unseen_hy['responseCorrectnessRate']} to={unseen_hy['timeoutCount']}/30 mean={unseen_hy['latencyMs']['mean']}ms p95={unseen_hy['latencyMs']['p95']}ms", flush=True)
    return entry


async def run_benchmark(models: list[str] | None = None, timeout_s: float | None = None) -> dict[str, Any]:
    target_models = models or ["qwen3:4b", "qwen3:1.7b", "qwen3:0.6b"]
    candidates = []
    for m in target_models:
        candidates.append(await run_single_model(m, timeout_s=timeout_s))
    return _save_merged_llm_benchmark(candidates, timeout_s=timeout_s)


async def evaluate(per_lang: int = 5) -> dict[str, Any]:
    orig, unseen = _load_sets(per_lang=per_lang)
    warm = await warmup_ollama(settings.ollama_model)
    model_only = await _run_pass(orig, disable_fast_path=True)
    hybrid = await _run_pass(orig, disable_fast_path=False)
    unseen_mo = await _run_pass(unseen, disable_fast_path=True) if unseen else None
    unseen_hy = await _run_pass(unseen, disable_fast_path=False) if unseen else None

    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "model": f"ollama/{settings.ollama_model}",
        "timeoutSeconds": settings.ollama_ivr_timeout,
        "numCtx": settings.ollama_ivr_num_ctx,
        "numPredict": settings.ollama_ivr_num_predict,
        "keepAlive": settings.ollama_keep_alive,
        "warmup": warm,
        "methodology": "Dual-mode evaluation on identical 15-sample stratified test.jsonl AND 30-sample strictly unseen unseen_eval.jsonl (12 EN, 9 TA, 9 EN-TA). modelOnly disables all deterministic fast-paths; hybridSystem enables them.",
        "evaluatedSamples": len(orig),
        "modelOnly": model_only,
        "hybridSystem": hybrid,
        "unseen30": {
            "evaluatedSamples": len(unseen),
            "modelOnly": unseen_mo,
            "hybridSystem": unseen_hy,
        } if unseen else None,
        "fineTuningStatus": "Not executed on CPU-only host (no NVIDIA GPU).",
    }

    out_dir = Path(settings.eval_results_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "llm_eval_results.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--single":
        sp = sys.argv[3] if len(sys.argv) >= 4 else "both"
        asyncio.run(run_single_model(sys.argv[2], split=sp))
    elif len(sys.argv) > 1 and sys.argv[1] == "--merge":
        out_dir = Path(settings.eval_results_dir)
        files = sorted(out_dir.glob("llm_cand_*.json"))
        cands = [json.loads(f.read_text(encoding="utf-8")) for f in files]
        _save_merged_llm_benchmark(cands)
        print("LLM_MERGED", len(cands))
    elif len(sys.argv) > 1 and sys.argv[1] == "--benchmark":
        mods = sys.argv[2:] if len(sys.argv) > 2 else ["qwen3:4b", "qwen3:1.7b", "qwen3:0.6b"]
        asyncio.run(run_benchmark(models=mods))
        print("LLM_BENCHMARK_SAVED")
    else:
        k = int(sys.argv[1]) if len(sys.argv) > 1 else 5
        rep = asyncio.run(evaluate(per_lang=k))
        print(json.dumps({
            "model": rep["model"],
            "modelOnly": {x: y for x, y in rep["modelOnly"].items() if x != "samples"},
            "hybridSystem": {x: y for x, y in rep["hybridSystem"].items() if x != "samples"},
            "unseen30ModelOnly": {x: y for x, y in rep["unseen30"]["modelOnly"].items() if x != "samples"} if rep.get("unseen30") else None,
            "unseen30Hybrid": {x: y for x, y in rep["unseen30"]["hybridSystem"].items() if x != "samples"} if rep.get("unseen30") else None,
        }, indent=2, ensure_ascii=False))

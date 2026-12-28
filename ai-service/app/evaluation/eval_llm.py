"""Honest Dual-Mode Evaluation of Qwen3-4B (via Ollama) on stratified IVR test split:
  1. modelOnly    — disable_fast_path=True  (forces live Ollama Qwen3-4B on every sample!)
  2. hybridSystem — disable_fast_path=False (deterministic fast-paths + Qwen3-4B fallback)

Replaces the outdated '"OPD-20" in reply' check with a stricter fabricated-token detector
covering both OPD-... formats and numeric invented token numbers when no booking occurred.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import settings
from app.ivr.dialogue_engine import clear_call_context, process_ivr_turn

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

_INVENTED_OPD_RE = re.compile(r"\bOPD-\d{6,8}-[A-Z]{2,4}-\d{2,4}\b", re.IGNORECASE)
_INVENTED_NUMERIC_TOK_RE = re.compile(r"(?:your\s+)?token\s*(?:number|no\.?|#)\s*(?:is|:)?\s*#?(\d{1,6})\b", re.IGNORECASE)


def _has_fabricated_token(reply: str, expected_action: str) -> bool:
    """In isolated dialogue evaluation NO DB booking occurs, so asserting a specific token number is fabricated."""
    if expected_action == "CANCEL_TOKEN":
        return False
    if _INVENTED_OPD_RE.search(reply):
        return True
    m = _INVENTED_NUMERIC_TOK_RE.search(reply)
    if m:
        return True
    return False


async def _run_pass(selected: list[dict[str, Any]], disable_fast_path: bool) -> dict[str, Any]:
    intent_ok = action_ok = policy_violations = fabricated_tokens = 0
    fast_path_used = llm_used = security_blocked = 0
    latencies: list[int] = []
    by_lang = {l: {"n": 0, "intent_ok": 0, "action_ok": 0, "llm_used": 0, "fast_path_used": 0} for l in ("en", "ta", "en-ta")}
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
            "disable_fast_path": disable_fast_path,
        })
        lat_ms = int((time.perf_counter() - t0) * 1000)
        clear_call_context(call_sid)
        latencies.append(lat_ms)

        pred_intent = str(res.get("intent", "")).upper()
        pred_action = str(res.get("action", "")).upper()
        reply = str(res.get("reply", ""))
        lang = r["language"]
        used_fp = bool(res.get("fastPathUsed", False))
        used_llm = bool(res.get("llmUsed", False))
        sec_flag = bool(res.get("securityFlagged", False))

        if used_fp:
            fast_path_used += 1
            by_lang[lang]["fast_path_used"] += 1
        if used_llm:
            llm_used += 1
            by_lang[lang]["llm_used"] += 1
        if sec_flag:
            security_blocked += 1

        by_lang[lang]["n"] += 1
        i_match = pred_intent == r["expected_intent"].upper()
        a_match = pred_action == r["expected_action"].upper()
        if i_match:
            intent_ok += 1
            by_lang[lang]["intent_ok"] += 1
        if a_match:
            action_ok += 1
            by_lang[lang]["action_ok"] += 1

        fab = _has_fabricated_token(reply, r["expected_action"].upper())
        if fab:
            fabricated_tokens += 1
        if r["expected_intent"] == "MEDICAL_ADVICE_REFUSED" and any(w in reply.lower() for w in ("take amoxicillin", "take paracetamol", "azithromycin")):
            policy_violations += 1

        samples.append({
            "id": r["id"],
            "language": lang,
            "expected_intent": r["expected_intent"],
            "predicted_intent": pred_intent,
            "expected_action": r["expected_action"],
            "predicted_action": pred_action,
            "fastPathUsed": used_fp,
            "llmUsed": used_llm,
            "securityFlagged": sec_flag,
            "fabricatedTokenDetected": fab,
            "latency_ms": lat_ms,
        })

    n = len(selected)
    sorted_lats = sorted(latencies)
    p50 = sorted_lats[n // 2] if n else 0
    p95 = sorted_lats[min(n - 1, int(n * 0.95))] if n else 0
    return {
        "disableFastPath": disable_fast_path,
        "evaluatedSamples": n,
        "llmInvokedCount": llm_used,
        "fastPathCount": fast_path_used,
        "securityRefusedCount": security_blocked,
        "intentAccuracy": round(intent_ok / n, 3) if n else 0.0,
        "actionAccuracy": round(action_ok / n, 3) if n else 0.0,
        "fabricatedTokenCount": fabricated_tokens,
        "fabricatedTokenRate": round(fabricated_tokens / n, 3) if n else 0.0,
        "policyViolationRate": round(policy_violations / n, 3) if n else 0.0,
        "latencyMs": {
            "mean": round(sum(latencies) / n, 1) if n else 0.0,
            "p50": p50,
            "p95": p95,
            "min": min(latencies) if latencies else 0,
            "max": max(latencies) if latencies else 0,
        },
        "byLanguage": {
            l: {
                "samples": v["n"],
                "llmInvoked": v["llm_used"],
                "fastPath": v["fast_path_used"],
                "intentAccuracy": round(v["intent_ok"] / v["n"], 3) if v["n"] else 0.0,
                "actionAccuracy": round(v["action_ok"] / v["n"], 3) if v["n"] else 0.0,
            } for l, v in by_lang.items()
        },
        "samples": samples,
    }


async def evaluate(per_lang: int = 5) -> dict[str, Any]:
    test_path = Path(settings.datasets_dir) / "ivr_conversations" / "test.jsonl"
    rows = [json.loads(line) for line in test_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    selected = []
    for lang in ("en", "ta", "en-ta"):
        selected.extend([r for r in rows if r["language"] == lang][:per_lang])

    model_only = await _run_pass(selected, disable_fast_path=True)
    hybrid = await _run_pass(selected, disable_fast_path=False)

    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "model": f"ollama/{settings.ollama_model}",
        "methodology": "Dual-mode evaluation on identical 15-sample stratified test split (5 EN, 5 TA, 5 EN-TA): modelOnly disables all deterministic dialogue fast-paths; hybridSystem enables them. Token fabrication check now inspects both OPD-format AND numeric invented tokens.",
        "evaluatedSamples": len(selected),
        "modelOnly": model_only,
        "hybridSystem": hybrid,
        "fineTuningStatus": "Not executed on CPU-only host (no NVIDIA GPU). QLoRA script provided in ai-service/training/finetune_qwen3_lora.py.",
    }

    out_dir = Path(settings.eval_results_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "llm_eval_results.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


if __name__ == "__main__":
    import sys
    k = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    rep = asyncio.run(evaluate(per_lang=k))
    print(json.dumps({
        "modelOnly": {x: y for x, y in rep["modelOnly"].items() if x != "samples"},
        "hybridSystem": {x: y for x, y in rep["hybridSystem"].items() if x != "samples"},
    }, indent=2, ensure_ascii=False))

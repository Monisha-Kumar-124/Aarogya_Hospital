"""Multi-Model ASR Benchmark & Evaluation for faster-whisper (INT8 CPU).

Reports BOTH:
  - rawWer        : exact legacy normalization (apples-to-apples before/after comparison)
  - normalizedWer : ITN-aligned normalization (aligns spoken number words <-> digits, 'dr' <-> 'doctor')

Supports:
  - Original 15-sample speech_eval.jsonl (apples-to-apples comparison vs historical 0.863 baseline)
  - Strictly unseen 30-sample unseen_speech_eval.jsonl (EN, EN-IN, TA, EN-TA, short, noisy 10/15 dB)
  - Multi-model head-to-head comparison (large-v3-turbo, small beam=1/2, base beam=1)

Transparently documented as synthetic TTS-to-ASR evaluation; real human-speech WER is NOT evaluated.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
from jiwer import cer, wer

from app.config import settings
from app.speech.asr import evict_whisper_model, get_whisper_model, transcribe_bytes

_WORD_DIGIT = {
    "zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
}
_EN_NUM_WORDS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}


def _norm_raw(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"[^\w\s\u0B80-\u0BFF]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _norm_itn(s: str) -> str:
    """Standard ASR ITN normalization for fair spoken-vs-digit comparison (reported separately from rawWer)."""
    s = _norm_raw(s)
    # Collapse common title & abbreviation variants
    s = re.sub(r"\bdoctor\b", "dr", s)
    s = re.sub(r"\bqueue\b", "queue", s)
    # Normalize compound tens like "fifty two" -> "52", "twenty four" -> "24", "five thirty" -> "5 30"
    toks = s.split()
    out: list[str] = []
    i = 0
    while i < len(toks):
        t = toks[i]
        # Spoken digit run (>=3 consecutive digit words) -> contiguous digit string
        if t in _WORD_DIGIT:
            j = i
            digits: list[str] = []
            while j < len(toks) and toks[j] in _WORD_DIGIT:
                digits.append(_WORD_DIGIT[toks[j]])
                j += 1
            if len(digits) >= 3:
                out.append("".join(digits))
                i = j
                continue
            if len(digits) == 1:
                out.append(digits[0])
                i += 1
                continue
        # Merge contiguous numeric tokens ("90000 00181" -> "9000000181")
        if t.isdigit():
            j = i
            parts: list[str] = []
            while j < len(toks) and toks[j].isdigit():
                parts.append(toks[j])
                j += 1
            if len(parts) >= 2 and sum(len(p) for p in parts) >= 5:
                out.append("".join(parts))
                i = j
                continue
            out.append(t)
            i += 1
            continue
        if t in _EN_NUM_WORDS and i + 1 < len(toks) and toks[i + 1] in _WORD_DIGIT and _EN_NUM_WORDS[t] >= 20:
            out.append(str(_EN_NUM_WORDS[t] + int(_WORD_DIGIT[toks[i + 1]])))
            i += 2
            continue
        if t in _EN_NUM_WORDS:
            out.append(str(_EN_NUM_WORDS[t]))
            i += 1
            continue
        out.append(t)
        i += 1
    return " ".join(out).strip()


def _synth_gtts(text: str, lang: str, tld: str = "co.in") -> bytes:
    from gtts import gTTS

    gtts_lang = "ta" if lang == "ta" else "en"
    buf = io.BytesIO()
    gTTS(text=text, lang=gtts_lang, tld=tld, slow=False).write_to_fp(buf)
    return buf.getvalue()


async def _synth_edge_neutral(text: str, lang: str) -> bytes | None:
    try:
        import edge_tts

        voice = settings.tts_ta_voice if lang == "ta" else settings.tts_en_voice
        comm = edge_tts.Communicate(text, voice, rate="+0%")
        chunks = bytearray()

        async def _collect():
            async for ch in comm.stream():
                if ch["type"] == "audio":
                    chunks.extend(ch["data"])

        await asyncio.wait_for(_collect(), timeout=6.0)
        return bytes(chunks) if chunks else None
    except Exception:
        return None


def _add_noise_wav(audio_bytes: bytes, ext: str, snr_db: float, seed: int = 42) -> bytes:
    with tempfile.TemporaryDirectory() as td:
        in_p = Path(td) / f"in{ext}"
        wav_p = Path(td) / "clean.wav"
        noisy_p = Path(td) / "noisy.wav"
        in_p.write_bytes(audio_bytes)
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(in_p), "-ar", "16000", "-ac", "1", "-f", "wav", str(wav_p)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=20,
        )
        with wave.open(str(wav_p), "rb") as wf:
            pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32)
        rng = np.random.default_rng(seed)
        sig_power = float(np.mean(pcm ** 2)) + 1e-6
        noise_power = sig_power / (10.0 ** (snr_db / 10.0))
        noise = rng.normal(0.0, np.sqrt(noise_power), size=pcm.shape).astype(np.float32)
        noisy = np.clip(pcm + noise, -32768, 32767).astype(np.int16)
        with wave.open(str(noisy_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(noisy.tobytes())
        return noisy_p.read_bytes()


def _pct(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, int(round((len(s) - 1) * q)))
    return round(float(s[idx]), 1)


def _hw_info() -> dict[str, Any]:
    return {
        "platform": platform.platform(),
        "cpuCount": os.cpu_count(),
        "computeType": settings.whisper_compute_type,
        "cpuThreads": settings.whisper_cpu_threads,
    }


async def _prepare_clips(rows: list[dict[str, Any]], use_gtts_for_in: bool = True) -> list[dict[str, Any]]:
    """Synthesizes each clip once so all models are benchmarked on identical audio bytes."""
    clips = []
    for r in rows:
        lang = r["language"]
        ref = r["reference_text"]
        accent = r.get("accent", "en-IN")
        audio: bytes | None = None
        engine = "edge-tts"
        ext = ".mp3"
        if accent == "en-IN" and use_gtts_for_in and lang in ("en-in", "en-ta"):
            audio = await asyncio.to_thread(_synth_gtts, ref, "en", "co.in")
            engine = "gtts-co.in"
        else:
            audio = await _synth_edge_neutral(ref, "ta" if lang == "ta" else "en")
            if not audio:
                audio = await asyncio.to_thread(_synth_gtts, ref, lang, "co.in")
                engine = "gtts-co.in"
        if r.get("snr_db") is not None:
            audio = await asyncio.to_thread(_add_noise_wav, audio, ext, float(r["snr_db"]))
            ext = ".wav"
            engine += f"+{r['snr_db']}dB"
        clips.append({**r, "audio_bytes": audio, "ext": ext, "ttsEngine": engine})
    return clips


def _score_model_on_clips(clips: list[dict[str, Any]], model_name: str, beam_size: int) -> dict[str, Any]:
    # Ensure model loaded before timing utterances
    t_load = datetime.now(timezone.utc)
    get_whisper_model(model_name)
    by_group: dict[str, dict[str, list[float]]] = {}
    samples: list[dict[str, Any]] = []
    raw_wers, itn_wers, cers, lats = [], [], [], []

    for idx, c in enumerate(clips, 1):
        lang_hint = c["language"]
        asr_res = transcribe_bytes(
            c["audio_bytes"],
            suffix=c["ext"],
            language=lang_hint,
            model_override=model_name,
            beam_size_override=beam_size,
        )
        hyp = asr_res["text"] or ""
        ref = c["reference_text"]

        rr, hr = _norm_raw(ref), _norm_raw(hyp)
        ri, hi = _norm_itn(ref), _norm_itn(hyp)
        rw = round(wer(rr, hr), 3) if hr else 1.0
        nw = round(wer(ri, hi), 3) if hi else 1.0
        cc = round(cer(rr, hr), 3) if hr else 1.0
        lat = float(asr_res["latency_ms"])

        raw_wers.append(rw)
        itn_wers.append(nw)
        cers.append(cc)
        lats.append(lat)

        grp = c.get("challenge_type", c["language"])
        lang_key = c["language"]
        if grp.startswith("short_"):
            lang_key = "short"
        elif grp.startswith("noisy_"):
            lang_key = "noisy"
        b = by_group.setdefault(lang_key, {"rw": [], "nw": [], "c": [], "l": []})
        b["rw"].append(rw)
        b["nw"].append(nw)
        b["c"].append(cc)
        b["l"].append(lat)

        samples.append({
            "id": c["id"],
            "language": c["language"],
            "group": lang_key,
            "ttsEngine": c["ttsEngine"],
            "reference": ref,
            "hypothesis": hyp,
            "rawWer": rw,
            "normalizedWer": nw,
            "cer": cc,
            "detectedLanguage": asr_res.get("detected_language"),
            "vadFallbackUsed": asr_res.get("vad_fallback_used", False),
            "langGuardTriggered": asr_res.get("language_guard_triggered", False),
            "latencyMs": int(lat),
        })
        if idx % 5 == 0 or idx == len(clips):
            print(f"      [{model_name} b={beam_size}] {idx}/{len(clips)} last={c['id']} lat={int(lat)}ms rW={rw} nW={nw}", flush=True)

    summary = {
        k: {
            "samples": len(v["rw"]),
            "avgRawWer": round(sum(v["rw"]) / len(v["rw"]), 3),
            "avgNormalizedWer": round(sum(v["nw"]) / len(v["nw"]), 3),
            "avgCer": round(sum(v["c"]) / len(v["c"]), 3),
            "avgLatencyMs": round(sum(v["l"]) / len(v["l"]), 1),
            "p95LatencyMs": _pct(v["l"], 0.95),
        }
        for k, v in by_group.items()
    }
    return {
        "model": model_name,
        "beamSize": beam_size,
        "evaluatedSamples": len(samples),
        "avgRawWer": round(sum(raw_wers) / len(raw_wers), 3) if raw_wers else None,
        "avgNormalizedWer": round(sum(itn_wers) / len(itn_wers), 3) if itn_wers else None,
        "avgCer": round(sum(cers) / len(cers), 3) if cers else None,
        "latencyMs": {
            "mean": round(sum(lats) / len(lats), 1) if lats else 0.0,
            "p50": _pct(lats, 0.50),
            "p95": _pct(lats, 0.95),
            "min": round(min(lats), 1) if lats else 0.0,
            "max": round(max(lats), 1) if lats else 0.0,
        },
        "byLanguage": summary,
        "startedAt": t_load.isoformat(),
        "samples": samples,
    }


async def _load_or_synth_clips() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    import pickle

    cache_p = Path("/tmp/asr_bench_clips.pkl")
    if cache_p.exists():
        data = pickle.loads(cache_p.read_bytes())
        return data["orig"], data["unseen"]

    orig_path = Path(settings.datasets_dir) / "speech_eval" / "speech_eval.jsonl"
    unseen_path = Path(settings.datasets_dir) / "speech_eval" / "unseen_speech_eval.jsonl"
    orig_rows_all = [json.loads(l) for l in orig_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    orig_rows = []
    for lang in ("en", "ta", "en-ta"):
        orig_rows.extend([r for r in orig_rows_all if r["language"] == lang][:5])
    unseen_rows = [json.loads(l) for l in unseen_path.read_text(encoding="utf-8").splitlines() if l.strip()]

    print(f"Synthesizing {len(orig_rows)} original + {len(unseen_rows)} unseen clips once...", flush=True)
    orig_clips = await _prepare_clips(orig_rows, use_gtts_for_in=False)
    unseen_clips = await _prepare_clips(unseen_rows, use_gtts_for_in=True)
    cache_p.write_bytes(pickle.dumps({"orig": orig_clips, "unseen": unseen_clips}))
    return orig_clips, unseen_clips


def _save_merged_benchmark(entries: list[dict[str, Any]]) -> dict[str, Any]:
    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "hardware": _hw_info(),
        "methodology": "Synthetic TTS-to-ASR roundtrip on identical cached audio bytes across all candidate models. Reports BOTH rawWer (exact legacy norm) and normalizedWer (ITN digit/title alignment). Real human speech WER is NOT evaluated.",
        "baselineHistorical": {
            "model": "large-v3-turbo",
            "beamSize": 1,
            "evaluatedSamples": 15,
            "avgRawWer": 0.863,
            "avgCer": 0.335,
            "avgLatencyMs": 18469.3,
        },
        "candidates": entries,
    }
    out_dir = Path(settings.eval_results_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "asr_benchmark_comparison.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return report


async def run_single_candidate(model_name: str, beam: int, split: str = "both") -> dict[str, Any]:
    orig_clips, unseen_clips = await _load_or_synth_clips()
    out_dir = Path(settings.eval_results_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe = model_name.replace("/", "_")
    out_path = out_dir / f"asr_cand_{safe}_b{beam}.json"
    entry: dict[str, Any] = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else {
        "config": f"{model_name}|beam={beam}",
        "model": model_name,
        "beamSize": beam,
    }
    print(f"--> Benchmarking faster-whisper {model_name} (beam={beam}, split={split})...", flush=True)
    if split in ("both", "orig15"):
        orig_res = await asyncio.to_thread(_score_model_on_clips, orig_clips, model_name, beam)
        entry["original15"] = {k: v for k, v in orig_res.items() if k != "samples"}
        entry["original15Samples"] = orig_res["samples"]
        out_path.write_text(json.dumps(entry, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"DONE {model_name}|b={beam} orig15: rawWER={orig_res['avgRawWer']} normWER={orig_res['avgNormalizedWer']} CER={orig_res['avgCer']} mean={orig_res['latencyMs']['mean']}ms", flush=True)
    if split in ("both", "unseen30"):
        unseen_res = await asyncio.to_thread(_score_model_on_clips, unseen_clips, model_name, beam)
        entry["unseen30"] = {k: v for k, v in unseen_res.items() if k != "samples"}
        entry["unseen30Samples"] = unseen_res["samples"]
        out_path.write_text(json.dumps(entry, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"DONE {model_name}|b={beam} unseen30: rawWER={unseen_res['avgRawWer']} normWER={unseen_res['avgNormalizedWer']} CER={unseen_res['avgCer']} mean={unseen_res['latencyMs']['mean']}ms p95={unseen_res['latencyMs']['p95']}ms", flush=True)
    if model_name != settings.whisper_model and split == "both":
        evict_whisper_model(model_name)
    return entry


async def run_benchmark(candidates: list[tuple[str, int]] | None = None) -> dict[str, Any]:
    if candidates is None:
        candidates = [("large-v3-turbo", 1), ("small", 1), ("small", 2), ("base", 1)]
    results = []
    for model_name, beam in candidates:
        results.append(await run_single_candidate(model_name, beam))
    return _save_merged_benchmark(results)


async def evaluate(per_lang: int = 5) -> dict[str, Any]:
    """Single-model evaluation matching current production config; writes asr_eval_results.json."""
    orig_clips, unseen_clips = await _load_or_synth_clips()
    orig_res = await asyncio.to_thread(_score_model_on_clips, orig_clips, settings.whisper_model, settings.whisper_beam_size)
    unseen_res = await asyncio.to_thread(_score_model_on_clips, unseen_clips, settings.whisper_model, settings.whisper_beam_size)

    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "model": f"faster-whisper ({settings.whisper_model}, {settings.whisper_compute_type}, CPU threads={settings.whisper_cpu_threads}, beam={settings.whisper_beam_size})",
        "hardware": _hw_info(),
        "methodology": "Synthetic TTS-to-ASR roundtrip on Dataset 6 (15 clips) and strictly unseen 30-clip held-out set (EN, EN-IN, TA, EN-TA, short, 10/15 dB SNR). Reports BOTH rawWer (exact legacy norm) and normalizedWer (English ITN digit/title alignment). Real human speech WER is NOT evaluated.",
        "accentEvaluationStatus": "Synthetic gTTS en-IN (co.in) subset evaluated on 6 unseen sentences; real human multi-accent speech WER is NOT evaluated.",
        "evaluatedSamples": orig_res["evaluatedSamples"],
        "avgWer": orig_res["avgRawWer"],
        "avgNormalizedWer": orig_res["avgNormalizedWer"],
        "avgCer": orig_res["avgCer"],
        "avgLatencyMs": orig_res["latencyMs"]["mean"],
        "latencyMs": orig_res["latencyMs"],
        "byLanguage": orig_res["byLanguage"],
        "samples": orig_res["samples"],
        "unseen30": unseen_res,
    }
    out_dir = Path(settings.eval_results_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "asr_eval_results.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return report


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "--single":
        sp = sys.argv[4] if len(sys.argv) >= 5 else "both"
        asyncio.run(run_single_candidate(sys.argv[2], int(sys.argv[3]), sp))
    elif len(sys.argv) > 1 and sys.argv[1] == "--merge":
        out_dir = Path(settings.eval_results_dir)
        files = sorted(out_dir.glob("asr_cand_*.json"))
        entries = [json.loads(f.read_text(encoding="utf-8")) for f in files]
        rep = _save_merged_benchmark(entries)
        print("MERGED", len(entries))
    elif len(sys.argv) > 1 and sys.argv[1] == "--benchmark":
        rep = asyncio.run(run_benchmark())
        print("BENCHMARK_SAVED", len(rep["candidates"]))
    else:
        n = int(sys.argv[1]) if len(sys.argv) > 1 else 5
        rep = asyncio.run(evaluate(per_lang=n))
        print(json.dumps({k: v for k, v in rep.items() if k not in ("samples", "unseen30")}, indent=2, ensure_ascii=False))

"""Speech-to-Text service backed by faster-whisper (INT8 CPU / float16 GPU).

Optimizations:
- Single-pass 80–7800 Hz bandpass + DC-offset removal + soft RMS/peak normalization
- Script-matched prompts with zero patient names or token IDs (prevents prompt bleed)
- Fixes en-ta Tanglish Devanagari misclassification via Latin-script en decoding
- Supported-language guard (en/ta) when auto-detect picks an unsupported language (hi/ur/etc.)
- Repetition-loop mitigation via temperature fallback tuple & repetition_penalty
- Short/noisy audio fallback: retries with vad_filter=False when VAD drops non-silent speech
- Transcript normalization: collapses spaced digits, fixes queue homophones, caps runaway loops
"""

from __future__ import annotations

import logging
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from app.config import settings

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_whisper_models: dict[str, Any] = {}
_whisper_error: str | None = None

# Minimal script-matched prompts with NO specific names or token IDs (prevents prompt-bleed hallucinations)
_PROMPT_EN = "Hospital OPD reception enquiry about doctor availability, timings, queue, and token booking."
_PROMPT_ENTA = "Hospital OPD Tanglish reception call about doctor, timing, queue, token booking, and cancellation."
_PROMPT_TA = "மருத்துவமனை ஓபிடி டோக்கன் பதிவு, மருத்துவர் இருப்பு மற்றும் ஆலோசனை நேரங்கள்."

_SUPPORTED_LANGS = ("en", "ta")
_SPACED_DIGITS_RE = re.compile(r"\b(?:\d[\s-]+){5,11}\d\b")
_QUEUE_HOMOPHONE_RE = re.compile(r"\b(q\s+(?:status|time|waiting|wait|line)|in\s+the\s+q|check\s+the\s+q)\b", re.IGNORECASE)


def get_whisper_model(model_name: str | None = None):
    global _whisper_error
    target = (model_name or settings.whisper_model).strip()
    if target in _whisper_models:
        return _whisper_models[target]
    with _lock:
        if target in _whisper_models:
            return _whisper_models[target]
        try:
            from faster_whisper import WhisperModel

            logger.info(
                "Loading faster-whisper model '%s' (%s, threads=%d)...",
                target,
                settings.whisper_compute_type,
                settings.whisper_cpu_threads,
            )
            loaded = WhisperModel(
                target,
                device="cpu",
                compute_type=settings.whisper_compute_type,
                cpu_threads=settings.whisper_cpu_threads,
                num_workers=1,
                download_root=settings.whisper_cache_dir,
            )
            _whisper_models[target] = loaded
            _whisper_error = None
            logger.info("Whisper model '%s' loaded successfully.", target)
            return loaded
        except Exception as exc:
            _whisper_error = str(exc)
            logger.error("Failed to load Whisper model '%s': %s", target, exc)
            raise


def evict_whisper_model(model_name: str) -> bool:
    """Frees memory after multi-model benchmarking."""
    with _lock:
        return _whisper_models.pop(model_name, None) is not None


def asr_status() -> dict[str, Any]:
    return {
        "model": settings.whisper_model,
        "computeType": settings.whisper_compute_type,
        "cpuThreads": settings.whisper_cpu_threads,
        "beamSize": settings.whisper_beam_size,
        "loaded": settings.whisper_model in _whisper_models,
        "loadedModels": list(_whisper_models.keys()),
        "error": _whisper_error,
    }


def _to_wav_16k(input_path: Path, output_path: Path) -> None:
    # Single-pass bandpass filter cuts low-freq hum & high-freq hiss cheaply on CPU
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(input_path),
        "-af",
        "highpass=f=80,lowpass=f=7800",
        "-ar",
        "16000",
        "-ac",
        "1",
        "-f",
        "wav",
        str(output_path),
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg conversion failed: {proc.stderr.decode(errors='ignore')[:300]}")


def _preprocess_waveform(audio):
    """DC-offset removal and soft RMS/peak normalization for consistent Whisper levels (<1 ms)."""
    import numpy as np

    if audio.size == 0:
        return audio
    audio = audio - float(np.mean(audio))
    rms = float(np.sqrt(np.mean(audio ** 2)))
    if rms > 1e-4:
        gain = min(0.08 / rms, 8.0)
        audio = audio * gain
    peak = float(np.max(np.abs(audio)))
    if peak > 0.92:
        audio = audio * (0.92 / peak)
    return audio.astype(np.float32, copy=False)


def _load_wav_float32(wav_path: Path):
    import wave
    import numpy as np

    with wave.open(str(wav_path), "rb") as wf:
        frames = wf.readframes(wf.getnframes())
        audio = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    return _preprocess_waveform(audio)


def _collapse_repetition_loops(text: str, max_consecutive: int = 10) -> str:
    """Caps pathological Whisper decoding loops (e.g. 'zero' repeated 25 times)."""
    tokens = text.split()
    if len(tokens) <= max_consecutive:
        return text
    out: list[str] = []
    run_word = ""
    run_len = 0
    for tok in tokens:
        key = tok.lower()
        if key == run_word:
            run_len += 1
        else:
            run_word = key
            run_len = 1
        if run_len <= max_consecutive:
            out.append(tok)
    return " ".join(out)


def _normalize_hospital_transcript(text: str, language: str | None = None) -> str:
    """Light post-processing for spoken hospital tokens, spaced phone digits, and homophones."""
    if not text:
        return ""
    out = re.sub(r"\s+", " ", text).strip()
    out = _collapse_repetition_loops(out, max_consecutive=10)
    out = re.sub(r"\bO\s*\.?\s*P\s*\.?\s*D\b", "OPD", out, flags=re.IGNORECASE)
    out = re.sub(r"\bE\s*\.?\s*N\s*\.?\s*T\b", "ENT", out, flags=re.IGNORECASE)
    out = re.sub(r"\bA\s*\.?\s*B\s*\.?\s*H\s*\.?\s*A\b", "ABHA", out, flags=re.IGNORECASE)
    out = _SPACED_DIGITS_RE.sub(lambda m: re.sub(r"[\s-]+", "", m.group(0)), out)
    out = _QUEUE_HOMOPHONE_RE.sub(lambda m: re.sub(r"\bq\b", "queue", m.group(0), flags=re.IGNORECASE), out)
    out = re.sub(
        r"\bOPD[\s-]+(\d{8})[\s-]+([A-Z]{3})[\s-]+(\d{3})\b",
        lambda m: f"OPD-{m.group(1)}-{m.group(2).upper()}-{m.group(3)}",
        out,
        flags=re.IGNORECASE,
    )
    for term in (
        "Cardiology",
        "Orthopedics",
        "Pediatrics",
        "Gynecology",
        "Dermatology",
        "Ophthalmology",
        "Neurology",
        "Dental",
        "General Medicine",
    ):
        out = re.sub(rf"\b{re.escape(term)}\b", term, out, flags=re.IGNORECASE)
    return out


def _pick_supported_language(info: Any) -> str:
    probs = dict(getattr(info, "all_language_probs", None) or [])
    if probs:
        en_p = float(probs.get("en", 0.0))
        ta_p = float(probs.get("ta", 0.0))
        return "ta" if ta_p > en_p else "en"
    det = str(getattr(info, "language", "en") or "en")
    return det if det in _SUPPORTED_LANGS else "en"


def _run_whisper(model, waveform, lang_arg: str | None, prompt_arg: str | None, beam_size: int, use_vad: bool):
    kwargs: dict[str, Any] = {
        "language": lang_arg,
        "beam_size": max(1, int(beam_size)),
        "best_of": 1,
        "temperature": (0.0, 0.2),
        "repetition_penalty": 1.08,
        "log_prob_threshold": -1.0,
        "condition_on_previous_text": False,
        "without_timestamps": True,
        "max_new_tokens": 64,
        "no_speech_threshold": 0.6,
        "compression_ratio_threshold": 2.2,
        "vad_filter": use_vad,
        "initial_prompt": prompt_arg,
    }
    if use_vad:
        kwargs["vad_parameters"] = {
            "onset": 0.35,
            "offset": 0.25,
            "min_speech_duration_ms": 100,
            "min_silence_duration_ms": 300,
            "speech_pad_ms": 200,
        }
    segments, info = model.transcribe(waveform, **kwargs)
    raw_text = " ".join(s.text.strip() for s in segments).strip()
    return raw_text, info


def transcribe_bytes(
    audio_bytes: bytes,
    suffix: str = ".webm",
    language: str | None = "auto",
    model_override: str | None = None,
    beam_size_override: int | None = None,
) -> dict[str, Any]:
    import numpy as np

    t0 = time.perf_counter()
    active_model_name = (model_override or settings.whisper_model).strip()
    beam_size = int(beam_size_override or settings.whisper_beam_size or 1)
    model = get_whisper_model(active_model_name)

    with tempfile.TemporaryDirectory() as td:
        in_file = Path(td) / f"input{suffix or '.webm'}"
        wav_file = Path(td) / "clean.wav"
        in_file.write_bytes(audio_bytes)
        _to_wav_16k(in_file, wav_file)
        waveform = _load_wav_float32(wav_file)

        lang_norm = (language or "auto").strip().lower()
        lang_arg: str | None = None
        prompt_arg: str | None = None
        if lang_norm in ("en", "en-in"):
            lang_arg = "en"
            prompt_arg = _PROMPT_EN
        elif lang_norm == "ta":
            lang_arg = "ta"
            prompt_arg = _PROMPT_TA
        elif lang_norm == "en-ta":
            # Tanglish uses Latin script; force English script so Whisper does not emit Devanagari/Hindi
            lang_arg = "en"
            prompt_arg = _PROMPT_ENTA

        rms = float(np.sqrt(np.mean(waveform ** 2))) if waveform.size > 0 else 0.0
        vad_fallback_used = False
        lang_guard_triggered = False

        raw_text, info = _run_whisper(model, waveform, lang_arg, prompt_arg, beam_size, use_vad=True)

        # Short or noisy non-silent audio fallback if VAD filtered out the utterance
        if not raw_text and rms > 0.003:
            vad_fallback_used = True
            raw_text, info = _run_whisper(model, waveform, lang_arg, prompt_arg, beam_size, use_vad=False)

        # Language guard for auto-detect: prevent decoding into unsupported scripts (Hindi, Urdu, etc.)
        det_lang = str(getattr(info, "language", lang_arg or "unknown") or "unknown")
        if lang_arg is None and det_lang not in _SUPPORTED_LANGS:
            lang_guard_triggered = True
            picked = _pick_supported_language(info)
            picked_prompt = _PROMPT_TA if picked == "ta" else _PROMPT_EN
            raw_text, info = _run_whisper(model, waveform, picked, picked_prompt, beam_size, use_vad=not vad_fallback_used)
            det_lang = picked

        text = _normalize_hospital_transcript(raw_text, lang_norm)
        latency_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "text": text,
            "detected_language": det_lang,
            "language_probability": round(float(getattr(info, "language_probability", 0.0)), 3),
            "model": active_model_name,
            "beam_size": beam_size,
            "vad_fallback_used": vad_fallback_used,
            "language_guard_triggered": lang_guard_triggered,
            "latency_ms": latency_ms,
        }

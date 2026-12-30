# Speech Recognition (ASR) & Local LLM Optimization Report

**System:** Aarogya Hospital — AI-Powered IVR & OPD Token Booking System  
**Date:** `2026-12-29`  
**Hardware Benchmarked:** `4 vCPU Intel(R) Xeon(R) CPU @ 2.00 GHz` (`x86_64`, CPU-only, no GPU), `15 GiB RAM`, `98 GB` disk (`52 GB` free)  
**Scope:** Simulated academic prototype (browser Virtual Phone, synthetic `seed=42` data, synthetic TTS-to-ASR evaluation). **Real human speech WER and human MOS studies are NOT evaluated.**

---

## 1. Root-Cause Analysis of Original Poor ASR WER (`0.863`)

The baseline `faster-whisper large-v3-turbo` (`int8`, CPU `threads=4`, `beam=1`) scored **`0.863` WER / `0.335` CER / `18,469.3 ms` avg latency** on `orig15` (`speech_eval.jsonl`) due to **five interacting root causes**:

1. **Tanglish (`en-ta`) Devanagari/Hindi script misclassification (largest error source):** `language="en-ta"` passed `language=None` to Whisper without script guidance. On romanized Tamil sentences (`ASR-ENTA-001` `"Enakku Cardiology-la..."`, `ASR-ENTA-005` `"Pediatrics-la Dr. appointment iruka ippo?"`), Whisper auto-detected Hindi and emitted **Devanagari script** (`WER 2.571` and `3.333`, pulling `en-ta` mean WER to **`1.586`**).
2. **Pathological Tamil repetition loop (`ASR-TA-002`):** Passing scalar `temperature=0.0` disabled Faster-Whisper's internal `compression_ratio_threshold=2.2` retry fallback, so 9 consecutive spoken Tamil zeros (`"பூஜ்ஜியம்"`) looped 25+ times (`WER 2.154`, `CER 1.231`).
3. **Missing waveform normalization & short-clip VAD fallback:** `asr.py` had no DC-offset removal, no RMS/peak normalization, and no retry when VAD dropped quiet/short non-silent speech.
4. **Spoken-digit vs numeral mismatch in references:** English references written as words (`"nine zero zero..."`, `"two zero two six..."`) were transcribed as digits (`"900000000001"`), inflating raw WER even when the meaning was correct. We now report **`rawWer`** (exact legacy norm) AND **`normalizedWer`** (English ITN digit/title alignment) separately.
5. **Model size mismatch for CPU-only hardware:** `large-v3-turbo` (~809M params) ran at **`11.8–18.5 s/clip`** on 4× 2.0 GHz Xeon CPUs — far too slow for live phone calls — while offering no accuracy advantage over `small` on unseen multilingual clips.

*(Also checked audio sampling rate/channels: `ffmpeg` cleanly converts incoming WebM/MP3/WAV to 16 kHz mono 16-bit PCM WAV with `highpass=f=80,lowpass=f=7800`. Reference transcripts in `speech_eval.jsonl` were verified aligned.)*

---

## 2. Root-Cause Analysis of Local LLM Timeouts (`12/15` Model-Only Timeouts)

Profiling `ollama/qwen3:4b` directly on `4 vCPU Intel Xeon @ 2.00 GHz` exposed **six root causes**:

1. **Insufficient CPU decode speed:** Cold run = **`44,152.8 ms`** (`35,912.6 ms` model load + `1,859.2 ms` prefill for 42 tok + `6,219.0 ms` gen for 26 tok = **`~4.2 tok/s`**). Warm run = **`6,519.0 ms`** for a tiny 26-token reply (`1,630.3 ms` prefill + `4,858.6 ms` gen = **`~5.4 tok/s`**).
2. **Startup warmup aborted too early:** `warmup_ollama()` had `timeout=30.0 s`, shorter than `qwen3:4b`'s **`35.9 s`** cold load — so warm-up silently failed on cold boots.
3. **Idle model unloading (`OLLAMA_KEEP_ALIVE="30m"`):** Verified live that `qwen3:4b` unloaded back to `340 MiB` after idle time, forcing a 35–44 s cold load on the next caller.
4. **Timeout shorter than actual CPU latency:** `dialogue_engine.py` enforced `timeout=8.5 s`, while `qwen3:4b` needed `12–24 s` for a full JSON turn — causing **`12 / 15` (`80%`)** `modelOnly` timeouts.
5. **Streaming per-chunk timeout vs wall-clock timeout:** `httpx.Timeout(15.0)` on streaming responses resets on every yielded token, allowing slow `qwen3:4b` streams to run **`23.7–29.4 s`** without triggering `TimeoutException`. Now wrapped in `asyncio.wait_for(..., timeout=eff_timeout)`.
6. **Prompt missing explicit intent/action enums & oversized context:** `num_ctx=1024` / `num_predict=75` with prose-only instructions caused `qwen3:4b` to invent non-canonical intent labels and waste decode tokens.

---

## 3. Exact Files & Configurations Modified

- [ai-service/app/config.py](file:///home/antigravity/hospital-ivr-opd/ai-service/app/config.py) — Defaults updated to `ollama_model="qwen3:1.7b"`, `whisper_model="small"`, `whisper_beam_size=1`, `ollama_keep_alive="-1"`, `ollama_num_threads=4`, `ollama_ivr_timeout=15.0`, unified `ollama_ivr_num_ctx=1024` / `ollama_admin_num_ctx=1024`, `ollama_ivr_num_predict=96` (EN/EN-TA) / `ollama_ivr_num_predict_ta=160` (TA), `ollama_admin_num_predict=100`, `ollama_admin_timeout=20.0`, `tts_speech_rate="+10%"`, `tts_tempo_factor=1.10`.
- [ai-service/app/speech/asr.py](file:///home/antigravity/hospital-ivr-opd/ai-service/app/speech/asr.py) — Added DC-offset removal + soft RMS/peak normalization (`_preprocess_waveform`), Latin-script `en-ta` decoding (`_PROMPT_ENTA`), `en`/`ta` supported-language guard for `auto`, `temperature=(0.0, 0.2)`, `repetition_penalty=1.08`, tuned `VadOptions` (`onset=0.35, offset=0.25, min_speech_duration_ms=100, min_silence_duration_ms=300, speech_pad_ms=200`) + non-silent empty-VAD fallback, spaced-digit collapsing, `Q -> queue` homophone fix, and runaway repetition-loop cap.
- [ai-service/app/speech/tts.py](file:///home/antigravity/hospital-ivr-opd/ai-service/app/speech/tts.py) — Natural female speaking pace updated to **`+10%` (`1.10x`)** across `edge-tts` (`en-IN-NeerjaNeural` / `ta-IN-PallaviNeural`), `gTTS` (`co.in` + `atempo=1.10`), and `espeak-ng` (`+f3`).
- [ai-service/app/llm/ollama_client.py](file:///home/antigravity/hospital-ivr-opd/ai-service/app/llm/ollama_client.py) — Pinned `keep_alive=-1`, `120 s` startup warmup, configurable `num_threads`, model override support, `load_duration_ms` / `eval_duration_ms` telemetry, and conservative `_salvage_truncated_json()` (only when `intent` and `action` were cleanly emitted).
- [ai-service/app/rag/embeddings.py](file:///home/antigravity/hospital-ivr-opd/ai-service/app/rag/embeddings.py) & [ai-service/app/rag/ingestion.py](file:///home/antigravity/hospital-ivr-opd/ai-service/app/rag/ingestion.py) — Added LRU query-embedding cache (256 entries) and monotonic `_KB_VERSION` counter incremented on re-ingestion.
- [ai-service/app/ivr/dialogue_engine.py](file:///home/antigravity/hospital-ivr-opd/ai-service/app/ivr/dialogue_engine.py) — Compact prompt with explicit intent/action enums (`reply <= 12 words`, `intent`/`action`/`slots` first); `asyncio.wait_for` true wall-clock timeout; Tamil `num_predict=160`; `rag_context[:320]`; KB-versioned 120 s public-IVR policy TTL cache strictly after Layer 0 + RAG RBAC + taint check; `NONE -> POLICY_INFO` promotion when grounded RAG retrieved; **routing fixes:** word-boundary `_alias_in_text()` for `"ENT"`, `CHECK_QUEUE` before `DOCTOR_AVAILABILITY` (and narrowed bare `"wait"`), weekend hours → `HOSPITAL_INFO`, `CANCEL_TOKEN` placed **above** `MY_BOOKING` with Tamil numeric token extraction (`என் டோக்கன் 2 ரத்து செய்`), and `"active appointment"` / `"call off"` phrases.
- [ai-service/app/assistant/admin_assistant.py](file:///home/antigravity/hospital-ivr-opd/ai-service/app/assistant/admin_assistant.py) — Unified `num_ctx=1024`, `num_predict=100`, `rag_context[:850]`, `asyncio.wait_for(..., timeout=20.0)`, and role-scoped KB-versioned 120 s TTL cache strictly for clean pure-policy `securityStatus == "OK"`, `tainted_stripped == 0` answers (never caching blocked/redacted responses or live analytics).
- [backend/src/main/java/com/hospital/ivr/service/TokenService.java](file:///home/antigravity/hospital-ivr-opd/backend/src/main/java/com/hospital/ivr/service/TokenService.java) & [backend/src/main/java/com/hospital/ivr/service/IvrService.java](file:///home/antigravity/hospital-ivr-opd/backend/src/main/java/com/hospital/ivr/service/IvrService.java) — Added `noRollbackFor` on `bookToken()` and auto-seeded 1 daily IST `GEN` token for `scen-booked` (`+91-90000-00365`) only when zero tokens exist for today IST.
- [docker-compose.yml](file:///home/antigravity/hospital-ivr-opd/docker-compose.yml), [.env.example](file:///home/antigravity/hospital-ivr-opd/.env.example), [scripts/download_models.sh](file:///home/antigravity/hospital-ivr-opd/scripts/download_models.sh), [scripts/download_models.ps1](file:///home/antigravity/hospital-ivr-opd/scripts/download_models.ps1), and [.github/workflows/deploy-azure.yml](file:///home/antigravity/hospital-ivr-opd/.github/workflows/deploy-azure.yml) — Aligned all non-secret defaults & safe in-place migration helper.
- New unseen held-out datasets (`0` overlap verified): [datasets/speech_eval/unseen_speech_eval.jsonl](file:///home/antigravity/hospital-ivr-opd/datasets/speech_eval/unseen_speech_eval.jsonl) (`30` clips) and [datasets/ivr_conversations/unseen_eval.jsonl](file:///home/antigravity/hospital-ivr-opd/datasets/ivr_conversations/unseen_eval.jsonl) (`30` utterances).
- Updated tests & scripts: [ai-service/tests/test_security_and_ivr.py](file:///home/antigravity/hospital-ivr-opd/ai-service/tests/test_security_and_ivr.py), [backend/src/test/java/com/hospital/ivr/HospitalBackendTests.java](file:///home/antigravity/hospital-ivr-opd/backend/src/test/java/com/hospital/ivr/HospitalBackendTests.java), [datasets/scripts/eval_latency.py](file:///home/antigravity/hospital-ivr-opd/datasets/scripts/eval_latency.py), and [datasets/scripts/generate_benchmark_charts.py](file:///home/antigravity/hospital-ivr-opd/datasets/scripts/generate_benchmark_charts.py).

---

## 4. ASR Benchmark Comparison (`datasets/eval_results/asr_benchmark_comparison.json`)

![ASR Benchmark Comparison](charts/asr_benchmark_comparison.png)

All 4 candidate configs were evaluated on **identical cached audio bytes** (`orig15` + strictly unseen `unseen30`, CPU `int8`, `threads=4`).

| Configuration | `orig15` rawWER | `orig15` normWER | `orig15` CER | `orig15` Mean | `unseen30` rawWER | `unseen30` normWER | `unseen30` CER | `unseen30` Mean / p95 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| *Historical baseline `large-v3-turbo\|b=1`* | *0.863* | *—* | *0.335* | *18,469.3 ms* | *—* | *—* | *—* | *—* |
| Optimized `large-v3-turbo\|b=1` | 0.326 | 0.239 | 0.156 | 13,033.1 ms | 0.234 | 0.183 | 0.105 | 11,789.6 / 13,319.0 ms |
| *Sweep `small\|b=1` (earlier sweep run)* | *0.332* | *0.242* | *0.167* | *3,771.0 ms* | *0.202* | *0.150* | *0.087* | *3,277.7 / 4,582.0 ms* |
| **DEPLOYED `small\|b=1` (canonical `asr_eval_results.json`)** | **0.361** | **0.271** | **0.174** | **3,632.6 ms** | **0.204** | **0.152** | **0.092** | **3,129.0 / 4,392.0 ms** |
| Optimized `small\|b=2` | 0.346 | 0.270 | 0.171 | 5,028.9 ms | 0.192 | 0.140 | 0.086 | 4,102.1 / 6,572.0 ms |
| Optimized `base\|b=1` | 0.492 | 0.431 | 0.241 | 1,567.7 ms | 0.330 | 0.285 | 0.127 | 1,414.5 / 1,883.0 ms |

### Deployed Canonical `small|b=1` Re-Run (`datasets/eval_results/asr_eval_results.json`)
- **`orig15` (`n=15`):** rawWER **`0.361`** (`-58.2%` vs `0.863` baseline), normWER **`0.271`**, CER **`0.174`** (`-48.1%`), mean **`3,632.6 ms`** (p50 `2,960 ms`, p95 `4,921 ms`, **5.1× faster**).
- **`unseen30` (`n=30`):** rawWER **`0.204`**, normWER **`0.152`**, CER **`0.092`**, mean **`3,129.0 ms`** (p50 `2,822 ms`, p95 `4,392 ms`):
  - `en` (`n=8`): rawWER `0.100`, normWER **`0.010`**, CER `0.092`, mean `2,877 ms`
  - `en-in` (`n=6`, synthetic `gTTS co.in`): rawWER `0.093`, normWER **`0.000`**, CER `0.078`, mean `2,774 ms`
  - `ta` (`n=8`): rawWER `0.400`, CER `0.134`, mean `4,099 ms`
  - `en-ta` (`n=4`): rawWER `0.389`, normWER `0.317`, CER `0.123`, mean `2,896 ms`
  - `short` (`n=2`): rawWER **`0.000`**, mean `2,317 ms`
  - `noisy` (`n=2`, 10/15 dB SNR): rawWER **`0.000`**, mean `2,600 ms`

**Why `small|b=1` won:** Beat optimized `large-v3-turbo|b=1` on unseen speech (`0.204` canonical / `0.202` sweep vs `0.234` rawWER, `0.092` / `0.087` vs `0.105` CER) at **~3.6–3.8× faster speed** and lower RAM. `base|b=1` degraded Tamil badly (`0.774`–`0.807` WER). `small|b=2` added +25–43% latency for negligible gain.

---

## 5. Local LLM Benchmark Comparison (`orig15` Sweep & Independent `n=36` Eval)

![LLM Benchmark Comparison](charts/llm_benchmark_comparison.png)

### A. Strictly `orig15` (`n=15`) Model Sweep (`datasets/eval_results/llm_benchmark_comparison.json`)
| Model | Warmup | Ollama RAM | `orig15` MO Intent / Act / TO / Mean | `orig15` HY Intent / Act / TO / Mean |
|---|---:|---:|---|---|
| *Historical `qwen3:4b` (8.5 s)* | *35.9 s load* | *~3.0 GiB* | *0.0% / 6.7% / 12/15 / 14,061 ms* | *33.3% / 33.3% / 3/15 / 4,408 ms* |
| Optimized `qwen3:4b` | 25.2 s | 3.01 GiB | 33.3% / 40.0% / 0/15* / 16,569 ms | 33.3% / 53.3% / 0/15* / 5,120 ms |
| **Selected: `qwen3:1.7b`** | **4.5 s** | **2.21 GiB** | **40.0% / 40.0% / 0/15 / 8,052 ms** | **46.7% / 46.7% / 0/15 / 2,202 ms** |
| `qwen3:0.6b` | 0.2 s warm | 635 MB | 13.3% / 33.3% / 0/15 / 4,381 ms | 26.7% / 33.3% / 0/15 / 1,519 ms |

*\*Note: Before adding `asyncio.wait_for`, `httpx`'s streaming timeout was per-chunk rather than wall-clock, so `qwen3:4b` took up to `29,445 ms` without throwing `TimeoutException`.*

### B. Independent Held-Out Frozen-Rule Evaluation (`datasets/eval_results/independent_model_eval_results.json`, `n=36`)
> **Retired Claim (`2026-12-30`):** The earlier `unseen_eval.jsonl` (`n=30`) **`90.0%` hybrid** figure (`rule=23/23`, `llm=4/7`) is **retired as non-independent** because routing rules were adjusted after earlier runs on that dataset.

Evaluated **once** on `datasets/ivr_conversations/independent_heldout_eval.jsonl` (`12 EN`, `12 TA`, `12 EN-TA`; `9 intents × 4`; **`0` exact normalized overlaps** across `212` prior unique utterances) with `dialogue_engine.py` **frozen**:
- **`ruleOnly`** (`_fast_path_rule_check`): **`15/36` (`41.7%`)**, macro-F1 **`0.442`**, coverage `23/36` (`65.2%` when matched), mean `0.2 ms` (EN `25.0%`, TA `41.7%`, EN-TA `58.3%`).
- **`modelOnly`** (`qwen3:1.7b`, `disable_fast_path=True`): **`16/36` (`44.4%`)**, macro-F1 **`0.429`**, **`5` timeouts**, mean **`8,163.6 ms`**, p50 `6,741 ms`, p95 `17,064 ms` (EN `50.0%`, TA `41.7%`, EN-TA `41.7%`).
- **`hybridSystem`** (`rule=15/23`, `llm=5/13`): **`20/36` (`55.6%`)**, macro-F1 **`0.540`**, **`0` timeouts**, mean **`1,711.2 ms`**, p50 `1 ms`, p95 `5,362 ms` (EN `58.3%`, TA `41.7%`, EN-TA `66.7%`).

---

## 6. Final Acceptance, Security & Live Latency Verification (`2026-12-30`)

![End-to-End Latency Breakdown](charts/latency_breakdown.png)

| Suite | Result | Key Details |
|---|---|---|
| Backend JUnit/MockMvc (`mvn -B -o test`) | **`11 / 11 PASSED`** | Includes `patientIdentityIsolationAndSessionTokenEnforced()` (`403`/`200`, non-enum, lockout), `noRollbackFor`, `scen-booked` auto-seeding |
| AI Service `pytest -v` | **`18 / 18 PASSED`** | Includes `test_other_patient_pii_all_8_audit_cases_and_paraphrases()`, 12 mandatory security cases, ASR norm/language guard, timeout recovery, JSON salvage, cache isolation |
| Patient Identity Isolation (`eval_identity_isolation.py`, `n=36`) | **Before `12/36` (`11` leaks) → After `36/36` (`0` leaks)** | Actual data disclosure test against cleanly rebuilt `backend` & `ai-service` images |
| Live 10-Scenario Acceptance (`eval_acceptance_ivr.py`) | **`10 / 10 PASSED`** | EN (`2.8 s` ASR), EN-IN (`3.3 s` ASR), TA (`4.3 s` ASR → `CHECK_QUEUE`), short `"Cardiology"` (HTTP 200), noisy 15 dB (`2.7 s`), Dermatology token `8` DB-verified + spoken aloud (`gTTS-en-IN-female`, **`+10%`**), `MY_BOOKING`, Sunday hours (`140 ms`), 4 concurrent calls, forced timeout recovery, mixed security query block (`BE_BULK_PII_01`) |
| DB Token Correctness (`eval_token_correctness.py`) | **`9 / 9 PASSED`** | Direct MySQL verification + fabricated/malformed/stale/cross-patient/anonymous negative tests |
| E2E API Integration (`e2e_verify.py`) | **`20 / 21 PASSED`** | Single literal `"optional"` substring check failed because `qwen3:1.7b` accurately replied `"strictly voluntary"` with 3 citations (`11,992 ms` cold); test left unmodified |
| Playwright Chromium UI (`playwright_verify.py`) | **`23 / 23 PASSED`** | `app_errors=0`, `http_errors=0`; cross-app token `10` sync, zero forbidden labels, persistent Alert Mark Reviewed |
| RAG Security E2E (`eval_rag_security.py --e2e`) | **`40/40` dev + `16/16` held-out attacks + `4/4` benign** | `0` leaks, `0` false blocks, `0` errors/timeouts |
| Live Latency (`eval_latency.py`, `n=20`) | **p50 `86 ms` / mean `1,306.1 ms` / p95 `16,561 ms`*** | Call start `35–45 ms`; IVR fast-paths `41–124 ms`; **`ivr_rag_llm_policy` miss `16,561 ms` → hit `129 ms`**; `ivr_rag_llm_facility` `6,867 ms`; Admin analytics `96–100 ms`; `admin_rag_llm` `86 ms` warm 120 s TTL hit† / cold `11,992 ms` in E2E; security refusals `789–869 ms`; expected `403`: `6 ms` |

*\*Statistical caveat: `p95` (`16,561 ms`) computed from `n=20` single-observation requests is highly sensitive to individual observations and is a weak estimate of tail latency.*  
*†`policy_abha_rag` hit the warm 120 s TTL cache warmed by `e2e_verify.py`/`playwright_verify.py` immediately prior.*

---

## 7. Hardware Resource Usage & Azure VM Recommendation

### Live Post-Optimization Footprint (`docker stats --no-stream`)
- `hospital-ollama` (`qwen3:1.7b`, pinned `Forever`, `ctx=1024`): **`2.316 GiB`**
- `hospital-ai-service` (`small int8` + `multilingual-e5-base` + `E5+LogReg`): **`1.445 GiB`**
- `hospital-backend`: **`502.5 MiB`**
- `hospital-mysql`: **`419.5 MiB`**
- `hospital-chromadb`: **`118.9 MiB`**
- `hospital-frontend`: **`5.1 MiB`**
- **Total 6-container RAM:** **`~4.78 GiB`** (down from **`~7.45 GiB`**, saving **`~2.67 GiB`**)
- **Disk usage:** `42G / 98G` (`45%`, `52G` free; Docker volumes `8.0 GiB` total)

### Honest Bottleneck & Least-Expensive Viable Azure Recommendation
Even with `small` + `qwen3:1.7b`, unified `num_ctx=1024`, and KB-versioned TTL policy caches, a **CPU-only 4 vCPU 2.0 GHz Xeon** remains compute-bound on **first-time uncached free-form RAG+LLM synthesis (`6.0–16.8 s`)** and **non-fast-path `modelOnly` Tamil turns (`~5.7 s`, `22.2%` intent on unseen30)**. Real-time responsiveness (<200 ms) is achieved on deterministic fast-paths and repeat policy cache hits (`48–147 ms`).

- **Lowest-cost academic demo option (no architecture change):** **`Standard_B4as_v2` or `Standard_D4as_v5` (4 vCPU, 8–16 GB RAM)** running the deployed `faster-whisper small (beam=1)` + `qwen3:1.7b` + `OLLAMA_KEEP_ALIVE=-1` stack (`~4.8 GiB` RAM, zero timeouts, ~3 s voice ASR, <150 ms fast-path IVR & cache hits).
- **Sub-second uncached ASR + `qwen3:4b` option (same architecture, existing `docker-compose.gpu.yml`):** Single-GPU **`Standard_NC4as_T4_v3` (NVIDIA T4 16 GB VRAM)** — cuts `large-v3-turbo` FP16 ASR to ~300–500 ms and `qwen3:4b` turns to ~0.5–1.5 s. *(Requires paid/quota-approved GPU VM; Azure for Students typically grants 0 GPU cores.)*
- **Not changed / not evaluated:** No paid external APIs added; real human speech & multi-accent audio corpus evaluation, model inversion defence, and GPU QLoRA fine-tuning remain future work.

---

## 8. Volume-Safe Docker Deployment Instructions

Never run `docker compose down -v`, `docker volume rm`, or `docker volume prune`.

```bash
cd /opt/aarogya-hospital
git pull origin main
docker compose config -q
docker compose up -d --build --remove-orphans
docker compose ps
```

Verify:
- `GET http://127.0.0.1:8000/health` → `ollama.configuredModel: "qwen3:1.7b"`, `asr.model: "small"`, `asr.beamSize: 1`, `loaded: true`
- `GET http://127.0.0.1:8080/actuator/health` → `{"status":"UP"}`
- `docker exec hospital-ollama ollama ps` → `qwen3:1.7b` with `UNTIL: Forever`
- `GET http://localhost:3000/admin/` & `GET http://localhost:3000/simulator/` → `HTTP 200`

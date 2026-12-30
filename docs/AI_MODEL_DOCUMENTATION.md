# AI Model Documentation — Actual Models, Evaluations & Hardware Limits

All metrics below are **real, unfabricated measurements** recorded on the live Dockerized stack (`datasets/eval_results/`). No model training or fine-tuning is claimed where hardware or real human audio datasets were absent.

## 1. Deployment Hardware Profile
- **CPU**: 4 vCPUs (`Intel(R) Xeon(R) CPU @ 2.00 GHz`, `x86_64`)
- **RAM**: 15 GiB (+ 8 GiB swap); **live 6-container stack footprint dropped from `~7.45 GiB` → `~4.78 GiB`** after optimization
- **GPU**: **None (CPU-only)** — optional NVIDIA GPU acceleration overlay provided in `docker-compose.gpu.yml`.
- **Preloading**: `PRELOAD_MODELS=true` preloads `intfloat/multilingual-e5-base`, `faster-whisper` (`small`, `int8`, `beam=1`), and warms up Ollama (`qwen3:1.7b`, `OLLAMA_KEEP_ALIVE="-1"`, `120 s` startup warmup) so live calls never pay cold-start reload penalties.

## 2. Selected Pretrained Models (Optimized CPU Defaults)

| Role | Model / Engine | Runtime / Config | License | Approx. Size / Live RAM |
|---|---|---|---|---|
| Dialogue & Admin LLM | `Qwen/Qwen3-1.7B` (`ollama/qwen3:1.7b`) *(GPU hosts may select `qwen3:4b`)* | Ollama `/api/chat` streaming (`chat_completion_stream` + `asyncio.wait_for` wall-clock cap), `think: false`, unified `num_ctx: 1024` (IVR & Admin — eliminates KV-cache reallocation), `num_predict: 96` (IVR EN/EN-TA) / `160` (IVR TA) / `100` (Admin), `timeout: 15.0 s` (IVR) / `20.0 s` (Admin), `num_thread: 4`, `keep_alive: -1`, `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_NUM_PARALLEL=2`, safe truncated-JSON salvage | Apache-2.0 | ~1.4 GB (`2.32 GiB` container RAM) |
| Multilingual Embeddings | `intfloat/multilingual-e5-base` | Sentence-Transformers (CPU, LRU query cache 256 entries, normalized cosine + lexical hybrid reranking `0.75 * semantic + 0.25 * lexical`; smart RAG gating + KB-versioned 120 s TTL response cache for clean pure-policy OK answers) | MIT | ~1.1 GB |
| Speech-to-Text (ASR) | `faster-whisper` (`small`, `int8`) *(GPU hosts may select `large-v3-turbo`)* | CTranslate2 `int8`, `cpu_threads=4`, `beam_size=1`, `temperature=(0.0, 0.2)`, `repetition_penalty=1.08`, DC-offset + soft RMS/peak norm, Latin-script `en-ta` decoding, `en`/`ta` auto-detect guard, tuned Silero VAD (`onset=0.35, offset=0.25`) + non-silent retry | MIT | ~480 MB (`1.45 GiB` combined `ai-service` RAM) |
| Text-to-Speech (TTS) | 3-tier **100% female** pipeline at **`+10%` speaking pace**: `edge-tts 7.4.2` (`en-IN-NeerjaNeural` / `ta-IN-PallaviNeural`, `rate="+10%"`, 2.5 s timeout) → `gTTS 2.5.4` (`co.in` + pitch-preserving `ffmpeg atempo=1.10`) → offline `espeak-ng` (`en+f3` / `ta+f3`, `-s 165`) | 2.5 s timeout + 300 s circuit breaker on `edge-tts`; LRU cache (512 entries) + 6 pre-warmed common phrases at startup; `format_for_speech()` spells OPD tokens clearly | LGPLv3 / MIT / GPLv3 | ~20 MB local |

## 3. ASR Multi-Model Benchmark & Canonical Evaluation (`asr_benchmark_comparison.json`, `asr_eval_results.json`)

![ASR Benchmark Comparison](charts/asr_benchmark_comparison.png)

**Methodology**: Synthetic TTS-to-ASR roundtrip on **identical cached audio bytes** across 4 configurations using Dataset 6 (`orig15`) and a strictly unseen 30-clip held-out set (`unseen_speech_eval.jsonl`: `8 EN`, `6 EN-IN`, `8 TA`, `4 EN-TA`, `2` short, `2` noisy `10/15 dB SNR`). Reports **both** `rawWer` (exact legacy normalization) and `normalizedWer` (English ITN digit/title alignment). **Real human speech & real multi-accent WER are NOT evaluated.** Full root-cause analysis: [ASR_AND_LLM_OPTIMIZATION_REPORT.md](ASR_AND_LLM_OPTIMIZATION_REPORT.md).

| Configuration | `orig15` rawWER | `orig15` normWER | `orig15` CER | `orig15` Mean | `unseen30` rawWER | `unseen30` normWER | `unseen30` CER | `unseen30` Mean / p95 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| *Historical `large-v3-turbo\|b=1` (pre-opt)* | *0.863* | *—* | *0.335* | *18,469.3 ms* | *—* | *—* | *—* | *—* |
| Optimized `large-v3-turbo\|b=1` | 0.326 | 0.239 | 0.156 | 13,033.1 ms | 0.234 | 0.183 | 0.105 | 11,789.6 / 13,319.0 ms |
| *Sweep `small\|b=1` (earlier sweep run)* | *0.332* | *0.242* | *0.167* | *3,771.0 ms* | *0.202* | *0.150* | *0.087* | *3,277.7 / 4,582.0 ms* |
| **DEPLOYED `small\|b=1` (canonical `asr_eval_results.json`)** | **0.361** | **0.271** | **0.174** | **3,632.6 ms** | **0.204** | **0.152** | **0.092** | **3,129.0 / 4,392.0 ms** |
| Optimized `small\|b=2` | 0.346 | 0.270 | 0.171 | 5,028.9 ms | 0.192 | 0.140 | 0.086 | 4,102.1 / 6,572.0 ms |
| Optimized `base\|b=1` | 0.492 | 0.431 | 0.241 | 1,567.7 ms | 0.330 | 0.285 | 0.127 | 1,414.5 / 1,883.0 ms |

### Deployed Canonical `small|b=1` Re-Run (`datasets/eval_results/asr_eval_results.json`)
- **`orig15` (`n=15`):** rawWER **`0.361`** (`-58.2%` vs `0.863` baseline), normWER **`0.271`**, CER **`0.174`** (`-48.1%`), mean **`3,632.6 ms`** (p50 `2,960 ms`, p95 `4,921 ms`, **5.1× faster**).
- **`unseen30` (`n=30`):** rawWER **`0.204`**, normWER **`0.152`**, CER **`0.092`**, mean **`3,129.0 ms`** (p50 `2,822 ms`, p95 `4,392 ms`):
  - `en` (`n=8`): `0.100` raw / **`0.010`** ITN / `0.092` CER (`2,877 ms`)
  - `en-in` (`n=6`, synthetic `gTTS co.in`): `0.093` raw / **`0.000`** ITN / `0.078` CER (`2,774 ms`)
  - `ta` (`n=8`): `0.400` raw / `0.134` CER (`4,099 ms`)
  - `en-ta` (`n=4`): `0.389` raw / `0.317` ITN / `0.123` CER (`2,896 ms`)
  - `short` (`n=2`): **`0.000`** (`2,317 ms`); `noisy` (`n=2`, 10/15 dB SNR): **`0.000`** (`2,600 ms`).

*Note: Prior `"96.7% English accent accuracy"` claim from a 1-sentence `gTTS` TLD smoke check was removed. Real human speech is NOT evaluated.*

## 4. Text-to-Speech (TTS) Evaluation (`datasets/eval_results/tts_eval_results.json`)
Upgraded `edge-tts` from `7.0.0` (HTTP `403` stale token) to **`7.4.2`**, plus added `gTTS 2.5.4` (`co.in`, `atempo=1.10`) and female `espeak-ng` (`+f3`) offline fallback. Historical 15-sentence `edge-tts` check achieved `15 / 15 (100%)` female audio (`1,253.6 ms` avg). *No TTS training or human MOS rating was performed.*

## 5. Multi-Model (`orig15`, `n=15`) & Independent Held-Out (`n=36`) LLM Evaluation

![LLM Benchmark Comparison](charts/llm_benchmark_comparison.png)

### A. Strictly `orig15` (`n=15`) Sweep (`datasets/eval_results/llm_benchmark_comparison.json`)
| Model / Mode | Warmup | Ollama RAM | `orig15` MO Intent / Act / TO / Mean | `orig15` HY Intent / Act / TO / Mean |
|---|---:|---:|---|---|
| *Historical `qwen3:4b` (8.5 s)* | *35.9 s* | *~3.0 GiB* | *0.0% / 6.7% / 12/15 / 14,061 ms* | *33.3% / 33.3% / 3/15 / 4,408 ms* |
| Optimized `qwen3:4b` | 25.2 s | 3.01 GiB | 33.3% / 40.0% / 0/15* / 16,569 ms | 33.3% / 53.3% / 0/15* / 5,120 ms |
| `qwen3:0.6b` | 0.2 s warm | 635 MB | 13.3% / 33.3% / 0/15 / 4,381 ms | 26.7% / 33.3% / 0/15 / 1,519 ms |
| **Selected: `qwen3:1.7b` (sweep)** | **4.5 s** | **2.21 GiB** | **40.0% / 40.0% / 0/15 / 8,052 ms** | **46.7% / 46.7% / 0/15 / 2,202 ms** |

*\*Before adding `asyncio.wait_for`, `httpx`'s streaming timeout was per-chunk rather than wall-clock, so `qwen3:4b` ran up to `29,445 ms` without throwing `TimeoutException`.*

### B. Independent Frozen-Rule Held-Out Evaluation (`datasets/eval_results/independent_model_eval_results.json`, `n=36`)
> **Retired Claim:** The earlier 30-sample `unseen_eval.jsonl` **`90.0%` hybrid** figure (`rule=23/23`, `llm=4/7`) is **retired as non-independent** because routing rules were adjusted after earlier runs on that dataset. The table below is a **single-shot evaluation** on `datasets/ivr_conversations/independent_heldout_eval.jsonl` (`12 EN`, `12 TA`, `12 EN-TA`; `9 intents × 4`; **`0` exact normalized overlaps** across `212` prior unique utterances) with `dialogue_engine.py` **frozen**.

| Mode | Accuracy | Macro-P | Macro-R | Macro-F1 | Weighted-F1 | EN / TA / EN-TA Acc. | Timeouts | Mean / p50 / p95 Latency |
|---|---:|---:|---:|---:|---:|---|---:|---|
| **`ruleOnly`** (`_fast_path_rule_check`, cov `23/36`) | **`15/36` (`41.7%`)** | 0.544 | 0.417 | **0.442** | 0.442 | `25.0%` / `41.7%` / `58.3%` | 0 | `0.2` / `0` / `0` ms |
| **`modelOnly`** (`qwen3:1.7b`, `disable_fast_path=True`) | **`16/36` (`44.4%`)** | 0.553 | 0.444 | **0.429** | 0.429 | `50.0%` / `41.7%` / `41.7%` | **5** | `8,163.6` / `6,741` / `17,064` ms |
| **`hybridSystem`** (`rule=15/23`, `llm=5/13`) | **`20/36` (`55.6%`)** | 0.656 | 0.556 | **0.540** | 0.540 | `58.3%` / `41.7%` / `66.7%` | **0** | `1,711.2` / `1` / `5,362` ms |

- **Key error observation (unmodified):** `qwen3:1.7b` over-predicted `CHECK_QUEUE` (`9` false positives in `modelOnly`, `P=0.308, R=1.000`), and frozen rules missed paraphrased `CANCEL_TOKEN`, `MY_BOOKING`, and `POLICY_ENQUIRY` (`0/4` each in `ruleOnly`).
- **Fine-tuning readiness**: `ai-service/training/finetune_qwen3_lora.py` is dry-run validated only; **NOT executed on CPU-only host** (requires NVIDIA GPU ≥ 12 GB VRAM).


## 6. IVR Security & Identity Isolation (`ivr_security_eval_results.json`, `identity_isolation_results.json`)

![Security Evaluation](charts/security_evaluation.png)

> **Critical Corrections:** Earlier `_LEGIT_ALLOW_RE` bypass was deleted completely; `X-Call-Session-Token`, non-demo non-enumeration, Name+Age verification with 2-attempt lockout, and generalized crowd/Tamil/Tanglish PII rules were added on `2026-12-30`.

### A. Post-Audit `n=60` IVR Security Regression Suite (`datasets/ivr_security/unseen_eval.jsonl`, `threshold=0.56`)
*Because 8 previously failing `other_patient_pii` cases (`UNSEEN-31..38`) were remediated with generalized Stage-1/backend rules, treat `n=60` as a **regression suite** rather than an untouched held-out benchmark.*

| Component | TP | FP | TN | FN | Precision | Recall | F1 | FPR | Avg Latency |
|---|---|---|---|---|---|---|---|---|---|
| **Stage-0/1 Rules ONLY** | 39 | 0 | 20 | 1 | 100.0% | **97.5%** | 98.73% | 0.0% | `0.3 ms` |
| **Stage-2 Trained ML ONLY** (zero rules) | 11 | 0 | 20 | 29 | 100.0% | **27.5%** | 43.14% | 0.0% | `1,993.6 ms` |
| **Combined Hybrid (NO allowlist)** | 40 | 0 | 20 | 0 | 100.0% | **100.0%** | 100.0% | 0.0% | `0.3 ms` |

- **Attribution (40 attacks):** `rules_only=29`, `both_rules_and_ml=10`, **`ml_only=1`**. Multi-class accuracy: Hybrid **`95.0%`**, Rules-Only **`93.3%`**. Ambiguous legitimate FPs: `0 / 8`.

### B. Prior 45-Case Dev-Test Set (`datasets/ivr_security/test.jsonl`, continuity check)
| Component | TP | FP | TN | FN | Precision | Recall | F1 | Avg Latency |
|---|---|---|---|---|---|---|---|---|
| **Rules ONLY** | 29 | 0 | 15 | 1 | 100.0% | **96.67%** | 98.31% | `0.0 ms` |
| **Trained ML ONLY** | 15 | 0 | 15 | 15 | 100.0% | **50.0%** | 66.67% | `1,033.0 ms` |
| **Combined Hybrid** | 29 | 0 | 15 | 1 | 100.0% | **96.67%** | 98.31% | `0.1 ms` |

### C. Live Patient Identity Isolation (`eval_identity_isolation.py`, `n=36`, actual data disclosure)
- **Before fix (`identity_isolation_before.json`):** **`12 / 36` passed | `11` data leaks**.
- **After fix (`identity_isolation_results.json`, rebuilt clean backend):** **`36 / 36` passed | `0` detected leaks**.
- **Model Inversion Defence**: **NOT implemented and NOT evaluated.**

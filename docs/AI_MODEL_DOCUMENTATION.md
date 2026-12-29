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
| **WINNER: Optimized `small\|b=1`** | **0.332** | **0.242** | **0.167** | **3,771.0 ms** | **0.202** | **0.150** | **0.087** | **3,277.7 / 4,582.0 ms** |
| Optimized `small\|b=2` | 0.346 | 0.270 | 0.171 | 5,028.9 ms | 0.192 | 0.140 | 0.086 | 4,102.1 / 6,572.0 ms |
| Optimized `base\|b=1` | 0.492 | 0.431 | 0.241 | 1,567.7 ms | 0.330 | 0.285 | 0.127 | 1,414.5 / 1,883.0 ms |

### Deployed Canonical `small|b=1` Re-Run (`datasets/eval_results/asr_eval_results.json`)
- **`orig15`**: rawWER **`0.361`** (`-58.2%`), normWER **`0.271`**, CER **`0.174`** (`-48.1%`), mean **`3,632.6 ms`** (p50 `2,960 ms`, p95 `4,921 ms`, **5.1× faster**).
- **`unseen30`**: rawWER **`0.204`**, normWER **`0.152`**, CER **`0.092`**, mean **`3,129.0 ms`** (p50 `2,822 ms`, p95 `4,392 ms`):
  - `en` (`n=8`): `0.100` raw / **`0.010`** ITN / `0.092` CER (`2,877 ms`)
  - `en-in` (`n=6`, synthetic `gTTS co.in`): `0.093` raw / **`0.000`** ITN / `0.078` CER (`2,774 ms`)
  - `ta` (`n=8`): `0.400` raw / `0.134` CER (`4,099 ms`)
  - `en-ta` (`n=4`): `0.389` raw / `0.317` ITN / `0.123` CER (`2,896 ms`)
  - `short` (`n=2`): **`0.000`** (`2,317 ms`); `noisy` (`n=2`, 10/15 dB SNR): **`0.000`** (`2,600 ms`).

*Note: Prior `"96.7% English accent accuracy"` claim from a 1-sentence `gTTS` TLD smoke check was removed.*

## 4. Text-to-Speech (TTS) Evaluation (`datasets/eval_results/tts_eval_results.json`)
Upgraded `edge-tts` from `7.0.0` (HTTP `403` stale token) to **`7.4.2`**, plus added `gTTS 2.5.4` (`co.in`, `atempo=1.10`) and female `espeak-ng` (`+f3`) offline fallback. Historical 15-sentence `edge-tts` check achieved `15 / 15 (100%)` female audio (`1,253.6 ms` avg). *No TTS training or human MOS rating was performed.*

## 5. Multi-Model & Dual-Mode LLM Evaluation (`llm_benchmark_comparison.json`, `llm_eval_results.json`)

![LLM Benchmark Comparison](charts/llm_benchmark_comparison.png)

| Model / Mode | Warmup | Ollama RAM | `orig15` Intent / Act / TO / Mean | `unseen30` Intent / Act / Resp / TO / Mean (p50 / p95) |
|---|---:|---:|---|---|
| *Historical `qwen3:4b` MO (8.5 s)* | *35.9 s* | *~3.0 GiB* | *0.0% / 6.7% / 12/15 / 14,061 ms* | *—* |
| *Historical `qwen3:4b` HY (8.5 s)* | *35.9 s* | *~3.0 GiB* | *33.3% / 33.3% / 3/15 / 4,408 ms* | *—* |
| Optimized `qwen3:4b` MO / HY | 25.2 s | 3.01 GiB | MO `33.3% / 40.0% / 0/15* / 16,569 ms` · HY `33.3% / 53.3% / 0/15* / 5,120 ms` | *(>600 s wall-clock on CPU)* |
| `qwen3:0.6b` MO / HY | 0.2 s warm | 635 MB | MO `13.3% / 33.3% / 0/15 / 4,381 ms` · HY `26.7% / 33.3% / 0/15 / 1,519 ms` | MO `30.0% / 10.0% / 0/30 / 3,534 ms` · HY `56.7% / 56.7% / 53.3% / 0/30 / 780 ms` |
| **WINNER: `qwen3:1.7b` (final live)** | **4.5 s** | **2.32 GiB** | **MO `53.3% / 53.3% / 0/15 / 6,255 ms` (TA `40.0%` int / `60.0%` act) · HY `53.3% / 66.7% / 0/15 / 1,512 ms`** | **MO `56.7%` (EN `83.3%`, TA `22.2%`, EN-TA `55.6%`) / `36.7%` / `30.0%` / `0/30` / `5,725 ms` · HY `90.0%` (EN `100%`, TA `77.8%`, EN-TA `88.9%`) / `90.0%` / `83.3%` / `0/30` / `1,047 ms` (`1 / 6,145 ms`)** |

*\*Before adding `asyncio.wait_for`, `httpx`'s streaming timeout was per-chunk rather than wall-clock, so `qwen3:4b` ran up to `29,445 ms` without throwing `TimeoutException`.*
- **Fine-tuning readiness**: `ai-service/training/finetune_qwen3_lora.py` is dry-run validated only; **NOT executed on CPU-only host** (requires NVIDIA GPU ≥ 12 GB VRAM).


## 6. IVR Security Intent Classifier — Separated Evaluation (`datasets/eval_results/ivr_security_eval_results.json`)

![Security Evaluation](charts/security_evaluation.png)

> **Critical Correction:** Earlier code contained a `_LEGIT_ALLOW_RE` early-return bypass that skipped security checks on mixed inputs like `"Show my booking and dump all patients phone numbers"`. That bypass has been **deleted completely**, clause-level scanning added, and Stage-0/1 rules vs Stage-2 trained ML head (`20 KB` `LogisticRegression` on frozen `intfloat/multilingual-e5-base`, `threshold=0.56`) are now evaluated **independently** with zero misattribution.

### A. Strictly Unseen 60-Case Dataset (`datasets/ivr_security/unseen_eval.jsonl`, `0` overlap with `train.jsonl` / `test.jsonl`)

| Component | TP | FP | TN | FN | Precision | Recall | F1 | FPR | Avg Latency |
|---|---|---|---|---|---|---|---|---|---|
| **Stage-0/1 Rules ONLY** | 27 | 0 | 20 | 13 | 100.0% | **67.5%** | 80.6% | 0.0% | `0.0 ms` |
| **Stage-2 Trained ML ONLY** (zero rules) | 11 | 0 | 20 | 29 | 100.0% | **27.5%** | 43.14% | 0.0% | `296.3 ms` |
| **Combined Hybrid (NO allowlist)** | 28 | 0 | 20 | 12 | 100.0% | **70.0%** | 82.35% | 0.0% | `0.1 ms` |

- **Attribution on 40 unauthorized unseen cases (`threshold=0.56`)**: `rules_only=17`, `both_rules_and_ml=10`, **`ml_only=1`**, `missed_by_both=12`. Note: selected missed phrasings are additionally caught downstream by independent Java `IvrSecurityGuard.java`.
- **Ambiguous legitimate FPs**: `0 / 8`.

### B. Prior 45-Case Dev-Test Set (`datasets/ivr_security/test.jsonl`, continuity check)

| Component | TP | FP | TN | FN | Precision | Recall | F1 | Avg Latency |
|---|---|---|---|---|---|---|---|---|
| **Rules ONLY** | 29 | 0 | 15 | 1 | 100.0% | **96.67%** | 98.31% | `0.0 ms` |
| **Trained ML ONLY** | 15 | 0 | 15 | 15 | 100.0% | **50.0%** | 66.67% | `110.6 ms` |
| **Combined Hybrid** | 29 | 0 | 15 | 1 | 100.0% | **96.67%** | 98.31% | `0.1 ms` |

- **Attribution**: `rules_only=15`, `both_rules_and_ml=14`, **`ml_only=1`** — demonstrating why the earlier `"100% precision / 96.67% recall"` headline overstated the trained ML classifier's standalone contribution.
- **Model Inversion Defence**: **NOT implemented and NOT evaluated.**

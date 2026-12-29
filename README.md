# Aarogya Hospital — AI-Powered IVR & OPD Token Booking System

A complete, Dockerized hospital outpatient registration and token booking platform featuring **two independent React 18 web applications** (packaged in **one combined Nginx Docker image**), a Java 21 / Spring Boot 3.3.4 core backend, MySQL 8.0, a Python FastAPI AI/RAG/Speech service, ChromaDB `0.5.23`, Ollama (`qwen3:1.7b` CPU default), and **5-layer access-controlled RAG security**.

---

## Independent Web Applications (Shared Backend & Database)

| Application | URL | Purpose |
|---|---|---|
| **Hospital Admin Dashboard** | `http://localhost:3000/admin/` | Live hospital overview KPIs & 4 dynamic charts, **Operations Assistant** (live database analytics, dynamic Recharts, policy answers with citations), Patient & OPD Token management, Departments/Doctors, Helpline Call & SMS logs, Knowledge Base & Security monitoring, Audit Logs |
| **Patient Helpline Desk (Virtual Phone)** | `http://localhost:3000/simulator/` | Feature-phone interface with natural female receptionist (**Ananya**) supporting English, Tamil & Tanglish voice/text/DTMF enquiries (hospital timings, departments, doctor availability, queues, public policies), **no-OTP OPD token booking**, **mandatory spoken token announcement**, and SMS confirmation logs |

> **Helpline Notice:** The displayed phone number `1800-XXX-XXXX` is a placeholder only. Use the browser-based Patient Helpline Desk for live interactive calls without paid telephony credentials.

---

## Quickstart Deployment

```bash
cp .env.example .env
docker compose build
docker compose up -d
```

Optional NVIDIA GPU overlay (enables GPU Ollama & FP16 Whisper `large-v3-turbo`):
```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d
```

Verify status and logs:
```bash
docker compose ps -a
docker compose logs -f
docker compose down          # stop containers (preserves volumes)
```

Everything initializes automatically on first start: Flyway schema (`V1__init_schema.sql` + `V2__ivr_security_alerts.sql`), 4 staff accounts, idempotent synthetic seeding dynamically anchored to **today's IST date** (`520` patients, `10` departments, `30` doctors, `60` sessions, `1,523` tokens, `180` call sessions, `780` transcript turns, `340` SMS logs), `ollama pull qwen3:1.7b`, background model preloading (`small` INT8 ASR, `multilingual-e5-base`, IVR security classifier head, Ollama warm-up pinned `Forever`), and ChromaDB ingestion (`32` operational docs / `93` chunks + `4` adversarial test fixtures).

### Development Accounts (Admin Dashboard — Dev Only)
| Role | Username | Password |
|---|---|---|
| Super Admin | `admin` | `Admin@123` |
| Hospital Admin | `ops_admin` | `OpsAdmin@123` |
| Receptionist | `reception` | `Reception@123` |
| Security Auditor | `auditor` | `Auditor@123` |

---

## Key Verified Results (Final Audit, `2026-12-29`)
> **Scope Notice:** Academic simulated prototype only (browser Virtual Phone, synthetic `seed=42` data, mock SMS, CPU-only 4-vCPU host). Passing these tests does **not** mean the system is production-secure. **Model inversion defence is NOT implemented or evaluated.** Speech evaluations use synthetic TTS-to-ASR audio only; **real human speech & multi-accent WER are NOT evaluated.** Full reports: [ASR_AND_LLM_OPTIMIZATION_REPORT.md](docs/ASR_AND_LLM_OPTIMIZATION_REPORT.md) and [SECURITY_REMEDIATION_AND_EVALUATION_REPORT.md](docs/SECURITY_REMEDIATION_AND_EVALUATION_REPORT.md).

- **Synthetic Datasets (`seed=42`)**: 8 core datasets + IVR security train (`120`), prior test (`45`), unseen eval (`60`) + held-out RAG E2E (`20`) + unseen ASR (`30`) & unseen IVR LLM (`30`).
- **Backend Tests (`mvn -B -o test`)**: **`10 / 10` passed** (includes `IvrSecurityGuard`, anonymous/cross-patient cancellation blocks, `TokenService.bookToken` `noRollbackFor`, daily IST token reset/concurrency, and `scen-booked` daily IST auto-seeding).
- **AI Service Unit & Regression Tests (`pytest -v`)**: **`17 / 17` passed** (12 mandatory security cases, ASR preprocessing/language guard, timeout recovery, Tamil cancel precedence, truncated-JSON salvage, and admin RAG cache role/KB-version isolation).
- **Live 10-Scenario Acceptance (`eval_acceptance_ivr.py`)**: **`10 / 10` passed** (EN/EN-IN/TA/short/noisy 15 dB voice ASR, Dermatology token `12` DB-verified + spoken aloud in female `+10%` voice, `MY_BOOKING`, Sunday hours, 4 concurrent calls, timeout recovery, mixed security query block).
- **DB-Verified Token Correctness (`eval_token_correctness.py`)**: **`9 / 9` passed**.
- **End-to-End API Integration (`e2e_verify.py`)**: **`20 / 21` passed** *(single literal `"optional"` substring check failed because `qwen3:1.7b` accurately answered `"strictly voluntary"` with 3 citations in `9.6 s` cold / cached on repeat; test left unmodified)*.
- **Playwright Chromium UI (`playwright_verify.py`)**: **`23 / 23` passed** (`app_errors=0`, `http_errors=0`; cross-app token sync, zero forbidden labels, persistent IVR Security Alert triage).
- **RAG Security (`rag_security_results.json`)**:
  - Dev 40-case suite (**pattern/RBAC filters ONLY, `0` LLM calls**): `40 / 40` blocked/sanitized.
  - Held-out 20-case E2E suite (**live `ollama/qwen3:1.7b`**): **`16 / 16` attacks passed (`0` leaks, `0` errors/timeouts)**; **`4 / 4` benign controls passed**.
- **IVR Security (`ivr_security_eval_results.json`, NO allowlist, `threshold=0.56`)**: Unseen 60-case: Rules-Only **`67.5%` recall** (`78.3%` binAcc); ML-Only **`27.5%` recall** (`51.7%` binAcc); Combined Hybrid **`70.0%` recall (`0` FP, F1 `82.35%`, `80.0%` binAcc)**; Prior 45-case: Combined **`97.8%` binAcc / `98.31%` F1**.
- **ASR (`asr_eval_results.json`, winning `faster-whisper small`, `int8`, `beam=1`, `threads=4`)**:
  - `orig15` (vs `0.863` baseline): rawWER **`0.361`** (`-58.2%`), normWER **`0.271`**, CER **`0.174`**, mean **`3.6 s`** (**5.1× faster** vs `18.5 s`).
  - `unseen30`: rawWER **`0.204`**, normWER **`0.152`**, CER **`0.092`**, mean **`3.1 s`**, p95 **`4.4 s`** (beats optimized `large-v3-turbo` `0.234` at 3.6× speed). **Real human speech & multi-accent WER are NOT evaluated.**
- **Local LLM (`llm_eval_results.json`, winning `ollama/qwen3:1.7b`, `keep_alive=-1`, `ctx=1024`, `num_predict=96` / `160` TA)**:
  - `orig15` MO/HY: **`0 / 15` timeouts** (down from `12 / 15`!), MO intent **`53.3%`** / action **`53.3%`** / mean **`6.3 s`** (TA `40.0%` intent / `60.0%` action); HY intent **`53.3%`** / action **`66.7%`** / mean **`1.5 s`** (`p50 7 ms`).
  - `unseen30` MO: intent **`56.7%`** (EN `83.3%`, TA `22.2%` / `44.4%` act, EN-TA `55.6%`), **`0 / 30` timeouts**, mean **`5.7 s`** (`30/30` invoked cleanly).
  - `unseen30` HY: intent **`90.0%`** (**EN `100.0%`**, TA `77.8%`, EN-TA `88.9%`), action **`90.0%`**, response correctness **`83.3%`**, **`0 / 30` timeouts**, mean **`1.05 s`**, p50 **`1 ms`**, p95 **`6.1 s`**.
- **Live Latency (`ivr_latency_comparison.json`, `n=20`)**: p50 **`104 ms`**, mean **`1,765.8 ms`** (**−42.2%** vs `3,052.7 ms`), p95 **`16,837 ms`** (`ivr_rag_llm_policy`: miss `16,837 ms` → hit **`133 ms`**; `ivr_rag_llm_facility`: **`5,997 ms`**; `admin_rag_llm`: miss **`9,485 ms`** → hit **`117 ms`**; `ivr_fast_path` hits `48–67 ms`; expected RBAC `403`: `12 ms`; total 6-container RAM **`~4.78 GiB`**).
- **Female Neural TTS (`+10%` pace)**: `edge-tts` (`en-IN-NeerjaNeural` / `ta-IN-PallaviNeural`) with `gTTS co.in` (`atempo=1.10`) & `espeak-ng +f3` fallbacks (no MOS study).

### Verified Benchmark Charts (`docs/charts/`)
- [ASR Benchmark Comparison](docs/charts/asr_benchmark_comparison.png) · [LLM Benchmark Comparison](docs/charts/llm_benchmark_comparison.png) · [Latency Breakdown](docs/charts/latency_breakdown.png) · [Security Evaluation](docs/charts/security_evaluation.png)

---

## Complete Documentation (`docs/`)
1. [PROJECT_DOCUMENTATION.md](docs/PROJECT_DOCUMENTATION.md) — Abstract, scope, requirements, stack, workflows, limitations
2. [SYSTEM_ARCHITECTURE.md](docs/SYSTEM_ARCHITECTURE.md) — 9 Mermaid diagrams & service communication matrix
3. [AI_MODEL_DOCUMENTATION.md](docs/AI_MODEL_DOCUMENTATION.md) — Pretrained models, Whisper `small` & `qwen3:1.7b` metrics, hardware limits, QLoRA script
4. [RAG_DOCUMENTATION.md](docs/RAG_DOCUMENTATION.md) — Hybrid ingestion/retrieval, E5 embeddings, ChromaDB, 5-layer security, dev + held-out benchmarks
5. [DATABASE_DOCUMENTATION.md](docs/DATABASE_DOCUMENTATION.md) — Mermaid ER diagram, 12 tables, constraints, indexes, dynamic-date idempotent seeding
6. [API_DOCUMENTATION.md](docs/API_DOCUMENTATION.md) — All REST APIs, webhooks, SSE events & auth headers
7. [DOCKER_DEPLOYMENT.md](docs/DOCKER_DEPLOYMENT.md) — Build, startup, ports, volumes, GPU overlay, troubleshooting
8. [TESTING_REPORT.md](docs/TESTING_REPORT.md) — Full test, before/after latency & benchmark report (unfabricated results)
9. [USER_MANUAL.md](docs/USER_MANUAL.md) — Admin Dashboard, Operations Assistant & Patient Helpline Desk walkthrough
10. [DATASET_DOCUMENTATION.md](docs/DATASET_DOCUMENTATION.md) — All 8 synthetic datasets, schemas, edge cases, validation
11. [MODEL_AND_DATASET_LICENSES.md](docs/MODEL_AND_DATASET_LICENSES.md) — Model/framework/dataset licences & India telephony provider comparison

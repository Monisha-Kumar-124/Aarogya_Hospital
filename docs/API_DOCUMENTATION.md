# API Documentation — REST Endpoints & Telephony Webhooks

Base URL (through Nginx reverse proxy): `http://localhost:3000`
Direct Backend URL (dev): `http://localhost:8080`

## Authentication
Admin APIs require a JWT Bearer token obtained via `POST /api/auth/login` (or `?token=<jwt>` for browser SSE streams).
Internal endpoints (`/api/internal/**`) require `X-Internal-Service-Key` matching `.env`.

---

## 1. Auth & Health

### `POST /api/auth/login` (Public)
- **Request**: `{"username": "admin", "password": "<demo-password>"}`
- **Response `200`**: `{"token": "<jwt>", "user": {"id": 1, "username": "admin", "fullName": "...", "role": "SUPER_ADMIN"}}`
- **Errors**: `401 Unauthorized` on invalid credentials.

### `GET /api/auth/me` (Authenticated)
Returns current JWT user profile.

### `GET /api/health` (Public)
Returns backend health, telephony adapter status, and AI service readiness.

---

## 2. Dashboard & Analytics

### `GET /api/overview` (Authenticated)
Returns aggregated live KPIs (`TODAY_OVERVIEW`), 30-day token trend, department load, IVR language distribution, live queue, and recent audit activity.

### `GET /api/analytics/templates` (Authenticated)
Returns the 15 strictly allow-listed read-only analytics template names.

### `GET /api/analytics/{template}?days=30` (Authenticated)
Executes a validated analytics template: `TODAY_OVERVIEW`, `DAILY_TOKEN_TREND` (includes `bookings`, `activeBookings`, `cancellations`), `DEPARTMENT_LOAD`, `WEEK_OVER_WEEK_COMPARISON`, `CANCELLATIONS_BY_DEPARTMENT`, `IVR_LANGUAGE_DISTRIBUTION`, `IVR_CALL_STATS`, `PATIENT_CATEGORY_DISTRIBUTION`, `MONTHLY_PERFORMANCE_SUMMARY`, `HOURLY_CALL_ACTIVITY`, `QUEUE_STATUS_BY_DEPARTMENT`, `DOCTOR_WORKLOAD`, `BOOKING_SOURCE_DISTRIBUTION`, `TOKEN_STATUS_SUMMARY`, `DEPARTMENT_CAPACITY_UTILIZATION`. Rejects unknown templates with `400 Bad Request`.

---

## 3. Patient Management

### `GET /api/patients?search=&status=&category=&abhaLinked=&page=0&size=20`
Roles: `SUPER_ADMIN`, `HOSPITAL_ADMIN`, `RECEPTIONIST`, `SECURITY_AUDITOR`. Mobile numbers are automatically masked for non-privileged roles.

### `GET /api/patients/{id}`
Returns full patient profile and historical OPD tokens.

### `POST /api/patients`
Roles: `SUPER_ADMIN`, `HOSPITAL_ADMIN`, `RECEPTIONIST`.
- **Request**: `{"fullName": "Ravi Kumar", "age": 34, "gender": "MALE", "mobileNumber": "+91-90000-00995", "city": "Chennai", "abhaLinked": false}`
- Optional `abhaId` **must** start with `DEMO-ABHA-` in demo mode.
- **Response `201`**: Created patient record; triggers `PATIENT_REGISTERED` SSE event and mock registration SMS.

---

## 4. OPD Token Management

### `GET /api/tokens?search=&deptCode=&status=&bookingDate=&page=0&size=20`
Returns paginated OPD tokens.

### `POST /api/tokens`
- **Request**: `{"patientId": 1, "departmentCode": "CAR", "doctorId": null, "bookingDate": "2026-12-22", "notes": ""}`
- **Response `201`**: Confirmed token (short sequential daily IST number starting at `1`: `"1"`, `"2"`, `"3"`, ...; historical tokens keep legacy `OPD-YYYYMMDD-DEP-NNN` format) with `queuePosition`.
- **Errors**: `409 Conflict` if duplicate active token exists or daily capacity is exhausted.

### `POST /api/tokens/{id}/cancel`
- **Request**: `{"reason": "Patient requested reschedule"}`
- Updates status to `CANCELLED`, logs mock cancellation SMS, emits SSE `TOKEN_CANCELLED`.

### `PATCH /api/tokens/{id}/status`
- **Request**: `{"status": "CHECKED_IN"}` (valid: `BOOKED`, `CHECKED_IN`, `IN_CONSULTATION`, `COMPLETED`, `NO_SHOW`).

---

## 5. Departments & Doctors

- `GET /api/departments` — Live booked count, remaining capacity, doctor counts.
- `PATCH /api/departments/{id}/capacity` — Roles: `SUPER_ADMIN`, `HOSPITAL_ADMIN`.
- `GET /api/doctors?deptCode=` — Roster with OPD session schedules.
- `PATCH /api/doctors/{id}/availability` — Toggle availability flag.

---

## 6. IVR, SMS, RAG, Security & Audit

- `GET /api/ivr/sessions?status=&language=&page=0&size=20`
- `GET /api/ivr/sessions/{id}` — Full bilingual transcript (Roles: `SUPER_ADMIN`, `HOSPITAL_ADMIN`, `SECURITY_AUDITOR`).
- `GET /api/ivr/stats`
- `GET /api/sms?type=&status=&page=0&size=25` (OTP digits masked in monitoring view).
- `GET /api/rag/documents` — KB document catalog annotated with `accessibleToRole`.
- `POST /api/rag/ingest` — Trigger ChromaDB re-index (Role: `SUPER_ADMIN`).
- `GET /api/rag/logs` — Audited RAG queries.
- `GET /api/security/events`, `GET /api/security/summary`
- `POST /api/security/probe` — Runs live 40-case RAG security benchmark against `ai-service`.
- `GET /api/audit?action=&actor=&page=0&size=30`

---

## 7. Operations Assistant

### `POST /api/assistant/chat`
Derives `username` and `role` strictly from verified JWT (never trusting client payload).
- **Request**: `{"message": "Show doctor workload this month", "conversationId": "conv-1"}`
- **Response `200`**: `{"answer": "...", "dataSources": ["Hospital Data"], "citations": [...], "chart": {"type": "bar", "title": "...", "xKey": "label", "series": [...], "data": [...]}, "securityStatus": "OK", "followUps": [...], "cacheHit": false}`

---

## 8. Patient Helpline / IVR Endpoints (Session-Token Protected After Call Start)

- `GET /api/simulator/info` — Public. Telephony mode, helpline placeholder (`1800-XXX-XXXX`), live departments, caller line profiles (zero PII).
- `POST /api/simulator/call/start` — Public. `{"callerMobile": "+91-90000-00181", "language": "en"}` → Issues a 256-bit `SecureRandom` `sessionToken` (stored in `ivr_call_sessions.context_json`). Pre-configured simulator demo mobiles (`14` test lines) auto-link for academic demo; **arbitrary non-demo mobiles NEVER auto-link or enumerate patient existence** (`patientLinked: false`, `lookupMatchType: "VERIFICATION_REQUIRED"`, identical generic greeting). Returns greeting + female TTS audio (`gender: "female"`) + live departments & doctors.
- **Required on all follow-up call endpoints** (missing/invalid token returns `HTTP 403` and logs `BE_SESSION_TOKEN_01`): `X-Call-Session-Token: <sessionToken>` header (or `sessionToken` body/query fallback).
- `POST /api/simulator/call/turn` — `{"callSid": "SIM-...", "userText": "...", "dtmfDigit": null}` + `X-Call-Session-Token` → Independent backend `IvrSecurityGuard` (including `BE_CROSS_PHONE_01` blocking foreign 10-digit mobiles, `BE_PAT_CODE_MISMATCH_01`, `BE_BULK_PII_01`, `BE_CROSS_USER_PII_01`, `BE_ABHA_ACCESS_01`, and `BE_PG_JAILBREAK_01`). Anonymous/unverified callers providing a mobile enter a non-enumerating `Name + Age` verification challenge (`2`-attempt lockout via `BE_IDENTITY_LOCKED_01`; placeholder names rejected). `BOOK_TOKEN`, `CANCEL_TOKEN`, and `MY_BOOKING` strictly require `identityVerified == true`. Confirmed tokens set `tokenAnnouncedAloud: true` and return female TTS audio explicitly speaking token number, department, doctor, room, date, and queue position.
- `POST /api/simulator/call/voice` — Multipart audio (`file`, `callSid`, `language`) + `X-Call-Session-Token` → Whisper `small` (`int8`, `beam_size=1` CPU default; optional `large-v3-turbo` on GPU overlay) ASR → receptionist turn → female TTS audio (`+10%`).
- `POST /api/simulator/call/end` — `{"callSid": "SIM-..."}` + `X-Call-Session-Token`
- `GET /api/simulator/call/{callSid}/sms` + `X-Call-Session-Token` — Session SMS log (token confirmation & cancellation copies; no OTP messages generated).

### Internal Service Endpoint (Service Key Required)
- `GET /api/internal/doctors` — Live doctor roster, room numbers, fees, availability, and active OPD session schedules consumed by `ai-service`.

---

## 9. Telephony Webhooks (Provider Adapters)

- `GET /api/webhooks/telephony/status`
- `POST /api/webhooks/telephony/twilio/inbound` — Returns valid TwiML `<Response><Gather>` XML.
- `POST /api/webhooks/telephony/twilio/gather` — Processes DTMF/speech digits and returns next TwiML prompt.
- `POST /api/webhooks/telephony/exotel/inbound` — Exotel-compatible inbound adapter response.

---

## 10. Real-Time SSE Stream

- `GET /api/events/stream?token=<jwt>` (`text/event-stream`)
- Events: `CONNECTED`, `TOKEN_BOOKED`, `TOKEN_CANCELLED`, `TOKEN_UPDATED`, `PATIENT_REGISTERED`, `IVR_CALL_UPDATED`, `SMS_SENT`, `SECURITY_EVENT`.

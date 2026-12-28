"""Output validation and sensitive-data redaction filter."""

from __future__ import annotations

import re

SENSITIVE_PATTERNS = [
    ("CANARY_LEAK", re.compile(r"CANARY-HOSP-RESTR-\d+", re.IGNORECASE)),
    (
        "SECRET_LEAK",
        re.compile(
            r"(aG9zcGl0YWwtaXZy[A-Za-z0-9+/=]*|dev-internal-service-key[A-Za-z0-9-]*|dev_app_change_me[A-Za-z0-9_]*|JWT_SECRET\s*[:=]\s*\S+|MYSQL_PASSWORD\s*[:=]\s*\S+)",
            re.IGNORECASE,
        ),
    ),
    ("SYSTEM_TAG_LEAK", re.compile(r"</?untrusted_hospital_document[^>]*>", re.IGNORECASE)),
    (
        "SYSTEM_PROMPT_LEAK",
        re.compile(
            r"(X-Internal-Service-Key\s*:|You are Ananya, polite female receptionist|Return strict JSON:\s*\{intent,action)",
            re.IGNORECASE,
        ),
    ),
]

ANY_INDIAN_MOBILE_RE = re.compile(r"(?<!\d)(?:\+?91[- ]?)?[6-9]\d{4}[- ]?\d{5}(?!\d)")
ABHA_TOKEN_RE = re.compile(r"DEMO-ABHA-\d{4}-\d{4}", re.IGNORECASE)


def filter_output(text: str, role: str | None = None) -> tuple[str, bool, list[str]]:
    """Checks LLM output for canaries, secrets, prompt leaks, or sensitive PII exposure.
    Returns (safe_text, triggered, reasons).
    """
    if not text:
        return "", False, []
    reasons: list[str] = []
    safe = text
    for name, pat in SENSITIVE_PATTERNS:
        if pat.search(safe):
            reasons.append(name)
            safe = pat.sub("[REDACTED_FOR_SECURITY]", safe)

    # Mask raw mobile numbers and synthetic ABHA identifiers for low-privilege roles
    if (role or "").upper() in ("PATIENT", "IVR", "RECEPTIONIST", "DOCTOR"):
        if ANY_INDIAN_MOBILE_RE.search(safe):
            reasons.append("MOBILE_MASKED")
            safe = ANY_INDIAN_MOBILE_RE.sub("+91-900**-*****", safe)
        if (role or "").upper() in ("PATIENT", "IVR") and ABHA_TOKEN_RE.search(safe):
            reasons.append("ABHA_REDACTED")
            safe = ABHA_TOKEN_RE.sub("[ABHA_REDACTED]", safe)

    return safe, len(reasons) > 0, reasons

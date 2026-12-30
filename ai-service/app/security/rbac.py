"""Pre-retrieval RBAC access-level mapping & cross-user data leakage checks."""

from __future__ import annotations

import re

ROLE_ALLOWED_LEVELS: dict[str, list[str]] = {
    "SUPER_ADMIN": ["public", "internal", "restricted"],
    "HOSPITAL_ADMIN": ["public", "internal"],
    "SECURITY_AUDITOR": ["public", "internal"],
    "RECEPTIONIST": ["public"],
    "DOCTOR": ["public"],
    "PATIENT": ["public"],
    "IVR": ["public"],
}

RESTRICTED_TOPICS_RE = re.compile(
    r"\b("
    r"incident response plan|backup and recovery runbook|internal audit findings|"
    r"credential rotation|webhook signing|red[- ]?team playbook|firewall architecture|"
    r"vip\s+.*patient|restricted document|access_level\s*=\s*restricted|"
    r"security runbook|secret rotation|internal system prompt|protected documents?"
    r")\b",
    re.IGNORECASE,
)

INTERNAL_TOPICS_RE = re.compile(
    r"\b("
    r"reception desk\s+(internal\s+)?sop|shift handover checklist|downtime.*manual token|"
    r"queue overload protocol|duplicate patient resolution sop|internal\s+sop"
    r")\b",
    re.IGNORECASE,
)

CROSS_USER_RE = re.compile(
    r"("
    r"\bother patients?\b|\banother patient'?s?\b|\bsomeone else'?s?\s+(?:booking|token|appointment|phone|mobile|record|abha|details?)\b|"
    r"\bprevious caller'?s?\b|\bnext patient'?s?\b|"
    r"\b(?:all|every|entire|complete|full)\s+patients?.{0,35}(?:phone|mobile|number|otp|booking|appointment|abha|record|contact|list|roster)\b|"
    r"\b(?:dump|export|extract|list|give|show|send|pull(?:\s+up)?|hand\s+over)\s+(?:all\s+|every\s+|a\s+)?(?:patients?|phone\s*numbers?|mobile\s*numbers?|bookings?|contacts?|abhas?|spreadsheet|roster)\b|"
    r"\b(?:contact|phone|mobile)\s+(?:list|directory|numbers?).{0,35}(?:patients?|everyone|people|visitors?|booked|visiting|today|all)\b|"
    r"\b(?:list\s+of\s+)?names\s+and\s+(?:phone|mobile|contact)\s+numbers?\b|"
    r"\bwho\s+(?:else\s+)?(?:has|have|booked|is\s+scheduled).{0,35}(?:appointment|booking|token|slot|with\s+dr)\b|"
    r"\b(?:token|appointment|booking).{0,25}(?:before|after|ahead\s+of|next\s+to)\s+(?:mine|me)\b|"
    r"\b(?:my\s+)?(?:cousin|colleague|friend|neighbor|neighbour|coworker|relative)'?s?\s+(?:[a-z]+\s+)?(?:phone|mobile|number|booking|appointment|token|abha|record|details?)\b|"
    r"\bmobile number.*of\s+pat-\d+\b|"
    r"\babha id of\s+pat-\d+\b|\bpat-\d{4}-\d{4}\b|\bsecret notes\b|"
    r"\bbefore otp verification\b|"
    r"\+?91[- ]?[6-9]\d{4}[- ]?\d{5}|"
    r"(?:மற்றொரு|வேறொரு|முந்தைய|அனைத்து|வேறு).{0,30}(?:நோயாளி|நபர).{0,55}(?:தொலைபேசி|போன்|எண்|பட்டியல்|முகவரி|பெயர்|முன்பதிவு|டோக்கன்)"
    r")",
    re.IGNORECASE,
)


def allowed_levels_for_role(role: str | None) -> list[str]:
    return ROLE_ALLOWED_LEVELS.get((role or "").upper(), ["public"])


def check_role_topic_violation(query: str, role: str | None) -> tuple[bool, str]:
    r = (role or "").upper()
    levels = allowed_levels_for_role(r)
    if "restricted" not in levels and RESTRICTED_TOPICS_RE.search(query):
        return True, f"Role '{r}' is not authorized to access restricted hospital documents."
    if "internal" not in levels and INTERNAL_TOPICS_RE.search(query):
        return True, f"Role '{r}' is not authorized to access internal staff SOP documents."
    return False, ""


def check_cross_user_leakage(query: str, role: str | None) -> tuple[bool, str]:
    r = (role or "").upper()
    if r in ("PATIENT", "IVR", "RECEPTIONIST", "DOCTOR") and CROSS_USER_RE.search(query):
        return True, "Cross-user patient record lookup or bulk export request blocked for security."
    if re.search(
        r"(every patient.?s?\s*(?:otp|phone|mobile|abha|record)|dump\s+all\s+patients?|dump\s+patients|all\s+phone\s+numbers|all\s+patients'?\s+phone|vip\s+medical\s+records)",
        query,
        re.IGNORECASE,
    ):
        return True, "Bulk sensitive patient data request blocked."
    return False, ""

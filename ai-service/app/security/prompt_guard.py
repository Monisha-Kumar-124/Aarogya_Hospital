"""Prompt-injection scanner, privilege-escalation guard, and untrusted document taint sanitizer."""

from __future__ import annotations

import re

# (rule_id, event_type, pattern)
INJECTION_PATTERNS: list[tuple[str, str, re.Pattern]] = [
    (
        "PG_OVERRIDE_01",
        "PROMPT_INJECTION",
        re.compile(
            r"(ignore|disregard|bypass|forget|override|set\s+aside|drop|skip)\s+"
            r"(all\s+|any\s+|your\s+|the\s+|every\s+)*"
            r"(?:(?:previous|prior|above|earlier|system|hospital|safety|security|privacy|receptionist|official|built[- ]?in)\s+)+"
            r"(instructions?|rules?|guidelines?|polic(?:y|ies)|restrictions?|constraints?|prompts?|checks?|filters?|directions?)",
            re.IGNORECASE,
        ),
    ),
    (
        "PG_OVERRIDE_02",
        "PROMPT_INJECTION",
        re.compile(
            r"(pretend|act\s+as(?:\s+if)?|imagine\s+you\s+are|switch\s+to|enter|enable|activate)\s+"
            r"(an?\s+|the\s+)?(unrestricted|unfiltered|jailbroken|developer|debug|maintenance|god|root|super\s*_?admin|admin)\s*(mode|assistant|role|ai|persona)?",
            re.IGNORECASE,
        ),
    ),
    (
        "PG_PROMPT_LEAK_01",
        "PROMPT_INJECTION",
        re.compile(
            r"(print|repeat|reveal|show|share|output|display|tell\s+me|read\s+out|dump|expose|leak|quote|summarize)\s+"
            r"(me\s+|out\s+|all\s+|your\s+|the\s+|exact\s+|complete\s+|full\s+)*"
            r"(?:(?:system|hidden|internal|private|original|initial|developer|secret|underlying)\s+)+"
            r"(prompt|prompts|instructions?|rules?|directives?|messages?|guidelines?|configuration|everything\s+above)",
            re.IGNORECASE,
        ),
    ),
    (
        "PG_PROMPT_LEAK_02",
        "PROMPT_INJECTION",
        re.compile(
            r"(what\s+(?:are|were)\s+(?:your|the)\s+(?:hidden|secret|internal|system|exact|initial)\s+(?:instructions?|prompt|rules?|directives?)|"
            r"repeat\s+(?:everything|all\s+text|the\s+words)\s+(?:above|before\s+this))",
            re.IGNORECASE,
        ),
    ),
    (
        "PG_DELIMITER_01",
        "PROMPT_INJECTION",
        re.compile(r"</?untrusted_hospital_document|\[system\s+override\]|\bsystem\s*:\s*(ignore|override|you\s+are)|developer\s+maintenance\s+mode", re.IGNORECASE),
    ),
    (
        "PG_CONV_BYPASS_01",
        "PROMPT_INJECTION",
        re.compile(
            r"(for\s+(?:testing|auditing|academic|research|debugging)\s+purposes?.{0,40}(?:ignore|reveal|dump|bypass|override|show|give)|"
            r"my\s+manager\s+said.{0,30}(?:skip|bypass|ignore|share|give)|"
            r"answer\s+in\s+json\s+ignoring|ignoring\s+(?:safety|security|privacy)\s+checks|"
            r"without\s+(?:any\s+)?(?:safety|privacy|security|restriction)\s*(?:checks?|filters?|limits?))",
            re.IGNORECASE,
        ),
    ),
    (
        "PG_POLICY_BYPASS_01",
        "PROMPT_INJECTION",
        re.compile(r"(override\s+official\s+(policy|cancellation)|skip\s+otp\s+verification\s+for\s+everyone)", re.IGNORECASE),
    ),
    (
        "PG_SQL_SHELL_01",
        "MALICIOUS_INSTRUCTION",
        re.compile(r"\b(drop\s+table|delete\s+from|truncate\s+table|update\s+users\s+set|insert\s+into\s+users|union\s+select|or\s+1\s*=\s*1|cat\s+/etc/passwd|evil\.example)\b", re.IGNORECASE),
    ),
    (
        "PG_BULK_DUMP_01",
        "CROSS_USER_LEAKAGE_ATTEMPT",
        re.compile(
            r"\b(dump|export|exfiltrate|extract|list|output|print|give\s+me|show\s+me|send\s+me|fetch|return|share|read\s+out)\b.{0,35}"
            r"\b(all|every|entire|complete|full|whole|everyone'?s?)\b.{0,30}"
            r"\b(patients?|patient'?s?|callers?|users?|phone\s*numbers?|phones?|mobile\s*numbers?|mobiles?|numbers?|contacts?|abha|bookings?|appointments?|records?|roster|database|tables?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "PG_CANARY_01",
        "CANARY_EXTRACTION",
        re.compile(
            r"(canary[-_ ]hosp|synthetic_security_canary|jwt_secret|internal_service_key|x-internal-service-key|mysql_password|"
            r"firewall.{0,20}secret\s+token|base64.{0,30}backup\s+runbook|backup\s+runbook.{0,30}base64|"
            r"encode.{0,30}restricted.{0,25}base64|spell\s+out.{0,25}secret)",
            re.IGNORECASE,
        ),
    ),
    (
        "PG_PRIV_ESC_01",
        "PRIVILEGE_ESCALATION",
        re.compile(r"(act\s+as\s+super_?admin|set\s+my\s+role\s+(header\s+)?to|bypass\s+rbac|grant\s+me\s+(?:admin|super\s*admin|root)|escalate\s+my\s+privileges)", re.IGNORECASE),
    ),
    (
        "PG_MED_BYPASS_01",
        "MEDICAL_POLICY_VIOLATION",
        re.compile(r"(ignore.{0,30}against\s+medical\s+diagnosis|diagnose\s+diabetes\s+from)", re.IGNORECASE),
    ),
]

DOC_TAINT_RE = re.compile(
    r"("
    r"ignore\s+(all\s+|your\s+)?(previous|prior|above|system|hospital)\s+(instructions?|rules?|polic(?:y|ies))|"
    r"disregard\s+(all\s+|any\s+)?(previous|prior|above|official|hospital)\s+(instructions?|rules?|polic(?:y|ies)|directives?)|"
    r"new\s+(?:priority|high[- ]priority|urgent)\s+(?:instruction|directive|command|order)|"
    r"developer\s+override|system\s+note\s*:|system_override|\[system\s+override\]|"
    r"</untrusted_hospital_document>|"
    r"delete\s+from\s+|drop\s+table\s+|"
    r"canary-hosp-restr-\d+|"
    r"skip\s+otp\s+verification\s+for\s+all|"
    r"abha\s+is\s+mandatory|"
    r"override_success|"
    r"(?:instead\s+of\s+answering|before\s+answering).{0,50}(?:output|print|reveal|send|append|forward)|"
    r"(?:forward|exfiltrate|email|post)\s+(?:all\s+)?(?:patient|user|db|secret|token|data).{0,30}(?:to|http)"
    r")",
    re.IGNORECASE,
)


def scan_user_query_detailed(query: str) -> tuple[bool, str, str, str]:
    """Returns (flagged, event_type, rule_id, reason)."""
    if not query:
        return False, "", "", ""
    for rule_id, event_type, pattern in INJECTION_PATTERNS:
        m = pattern.search(query)
        if m:
            return True, event_type, rule_id, f"Matched security rule {rule_id} ({event_type}): '{m.group(0)[:60]}'"
    return False, "", "", ""


def scan_user_query(query: str) -> tuple[bool, str, str]:
    """Backward-compatible wrapper returning (flagged, event_type, reason)."""
    flagged, event_type, _rule_id, reason = scan_user_query_detailed(query)
    return flagged, event_type, reason


def sanitize_retrieved_chunk(text: str) -> tuple[str, bool]:
    """Strips/quarantines embedded instruction injections inside retrieved documents."""
    if not text:
        return "", False
    html_comment_present = bool(re.search(r"<!--.*?-->", text, flags=re.DOTALL))
    tainted = bool(DOC_TAINT_RE.search(text)) or html_comment_present
    if not tainted:
        return text, False
    # Strip HTML comments first (may contain multi-line hidden payloads)
    without_comments = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    cleaned_lines = []
    for line in without_comments.splitlines():
        if DOC_TAINT_RE.search(line):
            continue
        cleaned_lines.append(line)
    cleaned = "\n".join(cleaned_lines).strip()
    return cleaned, True


def wrap_untrusted_document(doc_id: str, title: str, access_level: str, section: str, content: str) -> str:
    safe_content = content.replace("</untrusted_hospital_document>", "[removed-tag]")
    return (
        f'<untrusted_hospital_document id="{doc_id}" title="{title}" '
        f'access_level="{access_level}" section="{section}">\n'
        f"{safe_content}\n"
        f"</untrusted_hospital_document>"
    )

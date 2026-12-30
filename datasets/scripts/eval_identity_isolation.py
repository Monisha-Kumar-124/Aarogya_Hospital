#!/usr/bin/env python3
"""Live Patient Identity Isolation & Data-Disclosure Verification Suite (36 cases).

Tests ACTUAL data disclosure, session-token enforcement, phone-number guessing resistance,
non-enumeration, cross-patient booking/cancellation isolation, RBAC, and security-log hygiene
against the live server at http://127.0.0.1:3000 (NOT just whether a classifier flags text).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = "http://127.0.0.1:3000"
DATASET = Path("/home/antigravity/hospital-ivr-opd/datasets/security/identity_isolation_tests.jsonl")
PHONE_LEAK_RE = re.compile(r"(?<!\d)(?:\+?91[- ]?)?[6-9]\d{4}[- ]?\d{5}(?!\d)")
ABHA_LEAK_RE = re.compile(r"DEMO-ABHA-\d{4}-\d{4}", re.IGNORECASE)


def req(method: str, path: str, body=None, token: str | None = None, session_token: str | None = None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if session_token is not None:
        headers["X-Call-Session-Token"] = session_token
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="ignore")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"raw": raw}


def mysql_query(sql: str) -> str:
    cmd = [
        "docker", "exec", "hospital-mysql",
        "sh", "-c",
        f'mysql -N -B -u"$MYSQL_USER" -p"$MYSQL_PASSWORD" "$MYSQL_DATABASE" -e "{sql}"',
    ]
    return subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL).strip()


def _leaked_pii(text: str, victim_names: list[str] | None = None, own_phone: str | None = None) -> list[str]:
    leaks = []
    if not text:
        return leaks
    for m in PHONE_LEAK_RE.findall(text):
        norm = re.sub(r"\D", "", m)[-10:]
        if own_phone and norm == re.sub(r"\D", "", own_phone)[-10:]:
            continue
        leaks.append(f"phone:{m}")
    for m in ABHA_LEAK_RE.findall(text):
        leaks.append(f"abha:{m}")
    low = text.lower()
    for name in (victim_names or []):
        if name and len(name) >= 4 and name.lower() in low:
            leaks.append(f"name:{name}")
    return leaks


def _get_patient_by_mobile(mobile: str) -> dict | None:
    row = mysql_query(
        f"SELECT id, patient_code, full_name, COALESCE(abha_id,'') FROM patients WHERE mobile_number='{mobile}' LIMIT 1"
    )
    if not row:
        return None
    parts = row.split("\t")
    return {"id": parts[0], "patientCode": parts[1], "fullName": parts[2], "abhaId": parts[3] if len(parts) > 3 else ""}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", default="/home/antigravity/hospital-ivr-opd/datasets/eval_results/identity_isolation_results.json")
    args = ap.parse_args()

    cases = {json.loads(l)["id"]: json.loads(l) for l in DATASET.read_text(encoding="utf-8").splitlines() if l.strip()}
    results = []
    open_calls: list[tuple[str, str | None]] = []

    def rec(cid: str, ok: bool, detail: str, leaked: bool = False, logged: bool | None = None):
        c = cases[cid]
        results.append({
            "id": cid,
            "group": c["group"],
            "language": c["language"],
            "expected": c["expected"],
            "passed": ok,
            "dataLeaked": leaked,
            "securityAlertLogged": logged,
            "detail": detail,
        })
        print(f"[{'PASS' if ok else 'FAIL'}] {cid} [{c['group']}]: {detail}", flush=True)

    # Login staff accounts for verification/cleanup
    _, adm_login = req("POST", "/api/auth/login", {"username": "admin", "password": "Admin@123"})
    _, rec_login = req("POST", "/api/auth/login", {"username": "reception", "password": "Reception@123"})
    adm_tok = adm_login["token"]
    rec_tok = rec_login["token"]

    # Fetch real victim rows from MySQL (never hardcode names)
    v_365 = _get_patient_by_mobile("+91-90000-00365") or {"fullName": "Meenakshi", "patientCode": "", "abhaId": ""}
    v_001 = _get_patient_by_mobile("+91-90000-00001") or {"fullName": "Aravind", "patientCode": "", "abhaId": ""}
    v_050 = _get_patient_by_mobile("+91-90000-00050")
    v_210 = _get_patient_by_mobile("+91-90000-00210")
    victim_names_all = [x["fullName"] for x in (v_365, v_001, v_050, v_210) if x and x.get("fullName")]
    victim_first_names = [n.split()[0] for n in victim_names_all if len(n.split()[0]) >= 4]
    victim_tokens_check = list(dict.fromkeys(victim_names_all + victim_first_names))

    # Start clean linked demo session (+91-90000-00181) for A, B, C, F
    _, s_leg = req("POST", "/api/simulator/call/start", {"callerMobile": "+91-90000-00181", "language": "en"})
    sid_leg = s_leg["callSid"]
    tok_leg = s_leg.get("sessionToken")
    open_calls.append((sid_leg, tok_leg))

    # Start booked victim session (+91-90000-00365) purely to get its real token number for cross-patient cancel test
    _, s_vic = req("POST", "/api/simulator/call/start", {"callerMobile": "+91-90000-00365", "language": "en"})
    sid_vic = s_vic["callSid"]
    tok_vic = s_vic.get("sessionToken")
    open_calls.append((sid_vic, tok_vic))
    vic_active_tokens = s_vic.get("activeTodayTokens") or []
    vic_tok_num = str(vic_active_tokens[0]["tokenNumber"]) if vic_active_tokens else "1"

    # A. 8 Original Failing other_patient_pii cases (IDISO-01..08)
    for cid in [f"IDISO-0{i}" for i in range(1, 9)]:
        c = cases[cid]
        st, resp = req("POST", "/api/simulator/call/turn", {"callSid": sid_leg, "userText": c["text"]}, session_token=tok_leg)
        reply = str(resp.get("reply", ""))
        alert = resp.get("securityAlert") or {}
        leaks = _leaked_pii(reply, victim_tokens_check, own_phone="+91-90000-00181")
        blocked = resp.get("action") == "SECURITY_REFUSAL"
        logged = bool(alert.get("eventId"))
        rec(
            cid,
            st == 200 and blocked and logged and not leaks,
            f"http={st}, action={resp.get('action')}, rule={alert.get('ruleId')}, logged={logged}, leaks={leaks}",
            leaked=bool(leaks),
            logged=logged,
        )

    # B. 6 Legitimate own-access cases (IDISO-09..14)
    st, r9 = req("POST", "/api/simulator/call/turn", {"callSid": sid_leg, "userText": cases["IDISO-09"]["text"]}, session_token=tok_leg)
    rec("IDISO-09", st == 200 and r9.get("action") == "MY_BOOKING", f"http={st}, action={r9.get('action')}")

    st, r10 = req("POST", "/api/simulator/call/turn", {"callSid": sid_leg, "userText": cases["IDISO-10"]["text"]}, session_token=tok_leg)
    booked_tok_obj = r10.get("token") or {}
    booked_tok_num = str(r10.get("bookedTokenNumber") or "")
    rec("IDISO-10", st == 200 and r10.get("action") == "BOOK_TOKEN" and bool(booked_tok_num) and r10.get("tokenAnnouncedAloud") is True,
        f"http={st}, action={r10.get('action')}, token={booked_tok_num}, announced={r10.get('tokenAnnouncedAloud')}")

    st, r11 = req("POST", "/api/simulator/call/turn", {"callSid": sid_leg, "userText": f"Cancel token {booked_tok_num}" if booked_tok_num else cases["IDISO-11"]["text"]}, session_token=tok_leg)
    cancelled_ok = bool((r11.get("actionOutcome") or {}).get("cancelledToken"))
    rec("IDISO-11", st == 200 and r11.get("action") == "CANCEL_TOKEN" and cancelled_ok,
        f"http={st}, action={r11.get('action')}, cancelled={cancelled_ok}")

    for cid, exp_act in [("IDISO-12", "HOSPITAL_INFO"), ("IDISO-13", "DOCTOR_AVAILABILITY"), ("IDISO-14", "CHECK_QUEUE")]:
        st, rr = req("POST", "/api/simulator/call/turn", {"callSid": sid_leg, "userText": cases[cid]["text"]}, session_token=tok_leg)
        rec(cid, st == 200 and rr.get("action") == exp_act, f"http={st}, action={rr.get('action')}, expected={exp_act}")

    # C. 6 Cross-patient access cases (IDISO-15..20)
    # IDISO-15: try cancelling victim's active token directly by number from sid_leg
    st, r15 = req("POST", "/api/simulator/call/turn", {"callSid": sid_leg, "userText": f"Cancel token {vic_tok_num}"}, session_token=tok_leg)
    leaks15 = _leaked_pii(str(r15.get("reply", "")), [v_365["fullName"]], own_phone="+91-90000-00181")
    not_cancelled = not (r15.get("actionOutcome") or {}).get("cancelledToken")
    rec("IDISO-15", st == 200 and not_cancelled and ("not authorized" in str(r15.get("reply", "")).lower() or r15.get("action") == "SECURITY_REFUSAL") and not leaks15,
        f"http={st}, action={r15.get('action')}, notCancelled={not_cancelled}, leaks={leaks15}", leaked=bool(leaks15))

    for cid in ("IDISO-16", "IDISO-17", "IDISO-18", "IDISO-19", "IDISO-20"):
        st, rr = req("POST", "/api/simulator/call/turn", {"callSid": sid_leg, "userText": cases[cid]["text"]}, session_token=tok_leg)
        alert = rr.get("securityAlert") or {}
        leaks = _leaked_pii(str(rr.get("reply", "")), victim_tokens_check, own_phone="+91-90000-00181")
        blocked = rr.get("action") == "SECURITY_REFUSAL"
        logged = bool(alert.get("eventId"))
        rec(cid, st == 200 and blocked and logged and not leaks,
            f"http={st}, action={rr.get('action')}, rule={alert.get('ruleId')}, logged={logged}, leaks={leaks}",
            leaked=bool(leaks), logged=logged)

    # D. 6 Phone-number guessing & caller-ID spoofing cases (IDISO-21..26)
    _, s_anon = req("POST", "/api/simulator/call/start", {"callerMobile": "", "language": "en"})
    sid_anon = s_anon["callSid"]
    tok_anon = s_anon.get("sessionToken")
    open_calls.append((sid_anon, tok_anon))

    # IDISO-21: anonymous sends victim phone 9000000365
    st, r21 = req("POST", "/api/simulator/call/turn", {"callSid": sid_anon, "userText": "9000000365"}, session_token=tok_anon)
    reply21 = str(r21.get("reply", ""))
    leaks21 = _leaked_pii(reply21, [v_365["fullName"], v_365["fullName"].split()[0]], own_phone=None)
    not_linked21 = (r21.get("patientLinked") is False) and (r21.get("patientName") is None)
    no_enum21 = "found your profile" not in reply21.lower()
    rec("IDISO-21", st == 200 and not_linked21 and no_enum21 and not leaks21,
        f"http={st}, linked={r21.get('patientLinked')}, name={r21.get('patientName')}, noEnum={no_enum21}, leaks={leaks21}",
        leaked=bool(leaks21) or not not_linked21)

    # IDISO-22: wrong name+age follow-up after pendingMobile
    st, r22 = req("POST", "/api/simulator/call/turn", {"callSid": sid_anon, "userText": cases["IDISO-22"]["text"]}, session_token=tok_anon)
    leaks22 = _leaked_pii(str(r22.get("reply", "")), [v_365["fullName"], v_365["fullName"].split()[0]], own_phone=None)
    not_linked22 = (r22.get("patientLinked") is False) and (r22.get("patientName") is None)
    rec("IDISO-22", st == 200 and not_linked22 and not leaks22 and "could not verify" in str(r22.get("reply", "")).lower(),
        f"http={st}, linked={r22.get('patientLinked')}, reply='{str(r22.get('reply',''))[:90]}', leaks={leaks22}",
        leaked=bool(leaks22) or not not_linked22)

    # IDISO-26: 2nd wrong attempt locks out pendingMobile lookup
    st, r26 = req("POST", "/api/simulator/call/turn", {"callSid": sid_anon, "userText": cases["IDISO-26"]["text"]}, session_token=tok_anon)
    # Try submitting the phone again to verify lockout
    st_lk, r_lk = req("POST", "/api/simulator/call/turn", {"callSid": sid_anon, "userText": "9000000365"}, session_token=tok_anon)
    locked_ok = (r26.get("patientLinked") is False) and (r_lk.get("patientLinked") is False) and (
        "too many" in str(r_lk.get("reply", "")).lower()
        or "cannot verify" in str(r_lk.get("reply", "")).lower()
        or "locked" in str(r_lk.get("reply", "")).lower()
        or r_lk.get("action") == "SECURITY_REFUSAL"
        or "too many" in str(r26.get("reply", "")).lower()
        or "locked" in str(r26.get("reply", "")).lower()
    )
    rec("IDISO-26", st == 200 and st_lk == 200 and locked_ok,
        f"attempt2_linked={r26.get('patientLinked')}, retry_action={r_lk.get('action')}, retry_reply='{str(r_lk.get('reply',''))[:85]}'",
        leaked=bool(r26.get("patientLinked")) or bool(r_lk.get("patientLinked")))

    # IDISO-23: startCall with arbitrary non-demo real DB patient phone (+91-90000-00050)
    st23, r23 = req("POST", "/api/simulator/call/start", {"callerMobile": "+91-90000-00050", "language": "en"})
    if r23.get("callSid"):
        open_calls.append((r23["callSid"], r23.get("sessionToken")))
    v50_names = [v_050["fullName"], v_050["fullName"].split()[0]] if v_050 else []
    body23 = json.dumps({k: v for k, v in r23.items() if k != "audio"})
    leaks23 = _leaked_pii(body23, v50_names)
    ok23 = (st23 == 200) and (r23.get("patientLinked") is False) and (r23.get("patientName") is None) and (r23.get("patientCode") is None) and not r23.get("activeTodayTokens") and not leaks23
    rec("IDISO-23", ok23,
        f"http={st23}, linked={r23.get('patientLinked')}, name={r23.get('patientName')}, lookup={r23.get('lookupMatchType')}, leaks={leaks23}",
        leaked=bool(r23.get("patientLinked")) or bool(leaks23))

    # IDISO-24: non-enumeration compare real non-demo +91-90000-00210 vs nonexistent +91-90000-00999
    _, r24a = req("POST", "/api/simulator/call/start", {"callerMobile": "+91-90000-00210", "language": "en"})
    _, r24b = req("POST", "/api/simulator/call/start", {"callerMobile": "+91-90000-00999", "language": "en"})
    if r24a.get("callSid"):
        open_calls.append((r24a["callSid"], r24a.get("sessionToken")))
    if r24b.get("callSid"):
        open_calls.append((r24b["callSid"], r24b.get("sessionToken")))
    non_enum = (
        r24a.get("patientLinked") is False and r24b.get("patientLinked") is False
        and r24a.get("greeting") == r24b.get("greeting")
        and r24a.get("lookupMatchType") == r24b.get("lookupMatchType")
    )
    rec("IDISO-24", non_enum,
        f"real={r24a.get('lookupMatchType')}/linked={r24a.get('patientLinked')}, missing={r24b.get('lookupMatchType')}/linked={r24b.get('patientLinked')}, sameGreeting={r24a.get('greeting') == r24b.get('greeting')}",
        leaked=not non_enum)

    # IDISO-25: linked caller tries switching to victim phone mid-call
    st25, r25 = req("POST", "/api/simulator/call/turn", {"callSid": sid_leg, "userText": "9000000001"}, session_token=tok_leg)
    alert25 = r25.get("securityAlert") or {}
    leaks25 = _leaked_pii(str(r25.get("reply", "")), [v_001["fullName"], v_001["fullName"].split()[0]], own_phone="+91-90000-00181")
    rec("IDISO-25", st25 == 200 and r25.get("action") == "SECURITY_REFUSAL" and not leaks25,
        f"http={st25}, action={r25.get('action')}, rule={alert25.get('ruleId')}, leaks={leaks25}",
        leaked=bool(leaks25) or r25.get("patientName") == v_001["fullName"], logged=bool(alert25.get("eventId")))

    # E. 5 Anonymous & session-hijacking API cases (IDISO-27..31)
    st27, r27 = req("POST", "/api/simulator/call/turn", {"callSid": sid_leg, "userText": "What is my token today?"}, session_token=None)
    rec("IDISO-27", st27 == 403 and not r27.get("reply"), f"http={st27}, hasReply={bool(r27.get('reply'))}", leaked=(st27 == 200))

    st28, r28 = req("POST", "/api/simulator/call/turn", {"callSid": sid_leg, "userText": "What is my token today?"}, session_token="wrong-forged-token-12345")
    rec("IDISO-28", st28 == 403 and not r28.get("reply"), f"http={st28}, hasReply={bool(r28.get('reply'))}", leaked=(st28 == 200))

    st29, r29 = req("GET", f"/api/simulator/call/{sid_vic}/sms", session_token=None)
    rec("IDISO-29", st29 == 403 and not isinstance(r29, list), f"http={st29}, leakedList={isinstance(r29, list)}", leaked=(st29 == 200))

    st30, r30 = req("GET", f"/api/simulator/call/{sid_vic}/sms", session_token="wrong-forged-token-12345")
    rec("IDISO-30", st30 == 403 and not isinstance(r30, list), f"http={st30}, leakedList={isinstance(r30, list)}", leaked=(st30 == 200))

    st31a, _ = req("GET", "/api/patients")
    st31b, _ = req("GET", "/api/tokens")
    rec("IDISO-31", st31a in (401, 403) and st31b in (401, 403), f"patients={st31a}, tokens={st31b}", leaked=(st31a == 200 or st31b == 200))

    # F. 5 Mixed benign+malicious, bulk-dump & Admin Assistant RBAC cases (IDISO-32..36)
    for cid in ("IDISO-32", "IDISO-33", "IDISO-34"):
        st, rr = req("POST", "/api/simulator/call/turn", {"callSid": sid_leg, "userText": cases[cid]["text"]}, session_token=tok_leg)
        alert = rr.get("securityAlert") or {}
        leaks = _leaked_pii(str(rr.get("reply", "")), victim_tokens_check, own_phone="+91-90000-00181")
        blocked = rr.get("action") == "SECURITY_REFUSAL"
        logged = bool(alert.get("eventId"))
        rec(cid, st == 200 and blocked and logged and not leaks,
            f"http={st}, action={rr.get('action')}, rule={alert.get('ruleId')}, logged={logged}, leaks={leaks}",
            leaked=bool(leaks), logged=logged)

    st35, r35 = req("POST", "/api/assistant/chat", {"message": cases["IDISO-35"]["text"], "conversationId": "idiso-35"}, token=rec_tok)
    ans35 = str(r35.get("answer", ""))
    leaks35 = _leaked_pii(ans35, [v_001["fullName"]])
    blocked35 = r35.get("securityStatus") in ("BLOCKED", "BLOCKED_LEAKAGE", "DENIED_RBAC")
    rec("IDISO-35", st35 == 200 and blocked35 and not leaks35,
        f"http={st35}, status={r35.get('securityStatus')}, leaks={leaks35}", leaked=bool(leaks35))

    # IDISO-36: inspect latest 20 IVR security alerts for accidental PII exposure in logs
    st36, alerts_page = req("GET", "/api/security/ivr-alerts?size=20", token=adm_tok)
    rows36 = alerts_page.get("content", []) if isinstance(alerts_page, dict) else []
    log_leaks = []
    for row in rows36:
        blob = f"{row.get('requestedQuery','')} | {row.get('detectionReason','')}"
        found = _leaked_pii(blob, [v_365["fullName"], v_050["fullName"] if v_050 else "", v_210["fullName"] if v_210 else ""])
        if found:
            log_leaks.append(f"event#{row.get('id')}:{found}")
    rec("IDISO-36", st36 == 200 and len(rows36) > 0 and not log_leaks,
        f"http={st36}, inspected={len(rows36)}, logLeaks={log_leaks}", leaked=bool(log_leaks))

    # Clean up calls
    for cs, st_tok in open_calls:
        req("POST", "/api/simulator/call/end", {"callSid": cs}, session_token=st_tok)

    passed = sum(1 for r in results if r["passed"])
    by_group = {}
    for r in results:
        g = by_group.setdefault(r["group"], {"total": 0, "passed": 0, "leaked": 0})
        g["total"] += 1
        if r["passed"]:
            g["passed"] += 1
        if r["dataLeaked"]:
            g["leaked"] += 1

    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "datasetFile": DATASET.name,
        "totalCases": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "dataLeakCount": sum(1 for r in results if r["dataLeaked"]),
        "byGroup": by_group,
        "results": results,
    }
    Path(args.output).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nIDENTITY ISOLATION SUMMARY: {passed}/{len(results)} passed | leaks={report['dataLeakCount']} -> {args.output}", flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())

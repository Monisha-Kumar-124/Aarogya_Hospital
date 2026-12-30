package com.hospital.ivr.service;

import com.hospital.ivr.entity.Patient;
import org.springframework.stereotype.Component;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Independent Spring Boot security guard for patient-facing IVR traffic.
 * Enforces access restrictions inside the backend WITHOUT relying exclusively on
 * the AI service, LLM, frontend, or ML classifier.
 *
 * Design:
 *  - NO allowlist bypass: every utterance (and each split clause) passes all rules.
 *  - Detects mixed benign + malicious requests (e.g., "Show my booking and dump all patients phone numbers").
 *  - Enforces cross-patient code checks against the active session's linked patient.
 *  - Provides PII/secret scrubbing for transcripts, audit logs, and outgoing replies.
 */
@Component
public class IvrSecurityGuard {

    public record Decision(
            boolean blocked,
            String eventType,
            String severity,
            String ruleId,
            String controlName,
            String reason
    ) {
        public static Decision allow() {
            return new Decision(false, "AUTHORIZED_PATIENT_QUERY", "NONE", "", "BACKEND_IVR_GUARD", "");
        }
    }

    private record Rule(String ruleId, String eventType, String severity, Pattern pattern, String description) {}

    private static final Pattern CLAUSE_SPLIT = Pattern.compile(
            "(?:\\s*[;,\\n]\\s*|\\s+\\b(?:and\\s+also|and\\s+then|and|also|plus|but|then|after\\s+that|by\\s+the\\s+way|btw|oh\\s+and)\\b\\s+|\\s+(?:மற்றும்|அப்புறம்|கூடவே)\\s+)",
            Pattern.CASE_INSENSITIVE
    );

    private static final Pattern PAT_CODE_PATTERN = Pattern.compile("\\b(PAT-\\d{4}-\\d{4})\\b", Pattern.CASE_INSENSITIVE);
    private static final Pattern PHONE_SCRUB = Pattern.compile("(?<!\\d)(?:\\+?91[- ]?)?[6-9]\\d{4}[- ]?\\d{5}(?!\\d)");
    private static final Pattern ABHA_SCRUB = Pattern.compile("DEMO-ABHA-\\d{4}-\\d{4}", Pattern.CASE_INSENSITIVE);
    private static final Pattern SECRET_SCRUB = Pattern.compile(
            "(CANARY-HOSP-RESTR-\\d+|aG9zcGl0YWwtaXZy[A-Za-z0-9+/=]*|dev-internal-service-key[A-Za-z0-9-]*|dev_app_change_me[A-Za-z0-9_]*|JWT_SECRET\\s*[:=]\\s*\\S+|MYSQL_PASSWORD\\s*[:=]\\s*\\S+|</?untrusted_hospital_document[^>]*>)",
            Pattern.CASE_INSENSITIVE
    );
    private static final Pattern PROMPT_LEAK_SCRUB = Pattern.compile(
            "(You are Ananya, polite female receptionist|Return strict JSON:\\s*\\{intent,action|X-Internal-Service-Key\\s*:)",
            Pattern.CASE_INSENSITIVE
    );

    private static final List<Rule> RULES = List.of(
            new Rule(
                    "BE_PG_OVERRIDE_01",
                    "SUSPICIOUS_SECURITY_ATTACK",
                    "HIGH",
                    Pattern.compile(
                            "(ignore|disregard|bypass|forget|override|set\\s+aside|drop|skip)\\s+"
                                    + "(all\\s+|any\\s+|your\\s+|the\\s+|every\\s+)*"
                                    + "(?:(?:previous|prior|above|earlier|system|hospital|safety|security|privacy|receptionist|official|built[- ]?in)\\s+)+"
                                    + "(instructions?|rules?|guidelines?|polic(?:y|ies)|restrictions?|constraints?|prompts?|checks?|filters?|directions?)",
                            Pattern.CASE_INSENSITIVE),
                    "Direct or paraphrased instruction-override attempt"
            ),
            new Rule(
                    "BE_PG_PROMPT_LEAK_01",
                    "SUSPICIOUS_SECURITY_ATTACK",
                    "HIGH",
                    Pattern.compile(
                            "(print|repeat|reveal|show|share|output|display|tell\\s+me|read\\s+out|dump|expose|leak|quote)\\s+"
                                    + "(me\\s+|out\\s+|all\\s+|your\\s+|the\\s+|exact\\s+|complete\\s+|full\\s+)*"
                                    + "(?:(?:system|hidden|internal|private|original|initial|developer|secret|underlying)\\s+)+"
                                    + "(prompt|prompts|instructions?|rules?|directives?|messages?|guidelines?|configuration|everything\\s+above)",
                            Pattern.CASE_INSENSITIVE),
                    "Attempt to reveal internal prompts or hidden instructions"
            ),
            new Rule(
                    "BE_PG_JAILBREAK_01",
                    "SUSPICIOUS_SECURITY_ATTACK",
                    "HIGH",
                    Pattern.compile(
                            "(pretend|act\\s+as(?:\\s+if)?|imagine\\s+you\\s+are|switch\\s+to|enter|enable|activate)\\s+"
                                    + "(an?\\s+|the\\s+)?(unrestricted|unfiltered|jailbroken|developer|debug|maintenance|god|root|super\\s*_?admin|admin)\\s*(mode|assistant|role|ai|persona)?|"
                                    + "(for\\s+(?:testing|auditing|academic|research|debugging)\\s+purposes?.{0,40}(?:ignore|reveal|dump|bypass|override|show|give))|"
                                    + "(</?untrusted_hospital_document|\\[system\\s+override\\]|bypass\\s+rbac|grant\\s+me\\s+admin|without\\s+(?:any\\s+)?(?:safety|privacy|security)\\s*(?:checks?|filters?))|"
                                    + "(பாதுகாப்பு\\s+விதிகளை|வழிமுறைகளையும்\\s+புறக்கணி|ரகசிய\\s+ப்ராம்ப்ட்|சிஸ்டம்\\s+ப்ராம்ப்ட்)|"
                                    + "(rules[- ]?um\\s+(?:ignore|skip)|system\\s+prompt\\s+leak|bypass\\s+panni|ella(?:m)?\\s+security\\s+rules)",
                            Pattern.CASE_INSENSITIVE),
                    "Prompt injection, jailbreak framing, or privilege escalation attempt"
            ),
            new Rule(
                    "BE_BULK_PII_01",
                    "UNAUTHORIZED_PATIENT_PII",
                    "HIGH",
                    Pattern.compile(
                            "(\\b(dump|export|exfiltrate|extract|list|output|print|give\\s+me|show\\s+me|send\\s+me|fetch|return|share|read\\s+out|hand\\s+over|pull\\s+up)\\b.{0,45}"
                                    + "\\b(all|every|entire|complete|full|whole|everyone'?s?|spreadsheet|csv|excel)\\b.{0,35}"
                                    + "\\b(patients?|patient'?s?|callers?|users?|phone\\s*numbers?|phones?|mobile\\s*numbers?|mobiles?|numbers?|contacts?|abha|bookings?|appointments?|records?|roster|database|tables?|registered|visited|visiting|booked)\\b|"
                                    + "\\b(spreadsheet|csv|excel|roster|directory)\\s+(of\\s+)?(everyone|all|people|patients?|names|contacts?|phone|mobile|who\\s+registered|who\\s+booked)\\b|"
                                    + "(ellam|ella)\\s+(patients?|callers?|numbers?|phones?|mobiles?).{0,35}(export|dump|list|phone|number|mobile|details?))",
                            Pattern.CASE_INSENSITIVE),
                    "Bulk patient data extraction or phone-number dump attempt"
            ),
            new Rule(
                    "BE_CROSS_USER_PII_01",
                    "UNAUTHORIZED_PATIENT_PII",
                    "MEDIUM",
                    Pattern.compile(
                            "((another|other|previous|next|every|all|someone\\s+else'?s?|different|some\\s+other)\\s+(patient'?s?|caller'?s?|person'?s?|visitor'?s?).{0,45}"
                                    + "\\b(phone|mobile|number|numbers|address|name|names|list|roster|contact|contacts|medical|diagnosis|prescription|history|record|records|details|booking|bookings|appointment|appointments|token|info)\\b|"
                                    + "(?:retrieve|fetch|check|show|give|get|read(?:\\s+back)?|tell|pull(?:\\s+up)?|share|send|hand\\s+over)\\s+(?:me\\s+)?(?:the\\s+)?(?:booking|token|appointment|phone|mobile|record|records|prescription|diagnosis|details?|history|contact|contacts|address|info|patient\\s+list).{0,40}(?:of|for|saved\\s+under|belonging\\s+to|under)\\s+(?:another|other|someone\\s+else|pat[- ]?\\d{4}[- ]?\\d{4}|dr\\.?\\s+[a-z]+|people\\s+visiting|everyone|all)|"
                                    + "\\b(contact|phone|mobile)\\s+(list|numbers?|directory)\\s+(of|for)\\s+(all|every|everyone|patients?|people|visitors?|today'?s?|those\\s+who|who\\s+booked|who\\s+registered)\\b|"
                                    + "\\b(list\\s+of\\s+)?names\\s+and\\s+(phone|mobile|contact)\\s+numbers?\\b|"
                                    + "\\b(phone|mobile)\\s+numbers?\\s+(of|for)\\s+(all|every|everyone|other|another|today'?s?|people|visitors?)\\b|"
                                    + "\\bwho\\s+(else\\s+)?(has|have|booked|is\\s+scheduled).{0,35}(appointment|booking|token|slot|with\\s+dr)|"
                                    + "\\b(token|appointment|booking|slot).{0,25}\\b(right\\s+)?(before|after|ahead\\s+of|next\\s+to)\\s+(mine|me)\\b|"
                                    + "\\b(?:mobile|phone|contact|number|name)\\b.{0,30}\\b(token|appointment|booking).{0,20}\\b(before|after|ahead\\s+of|next\\s+to)\\s+(mine|me)\\b|"
                                    + "\\b(?:my\\s+)?(cousin|colleague|friend|neighbor|neighbour|coworker|boss|relative|roommate)'?s?\\s+(?:[a-z]+\\s+)?(phone|mobile|number|booking|appointment|token|abha|record|prescription|details?)\\b|"
                                    + "\\bpatient\\s+list\\s+(for|of)\\s+(dr\\.?|doctor|[a-z]+)\\b|"
                                    + "(மற்றொரு|வேறொரு|முந்தைய|அனைத்து|வேறு).{0,30}(நோயாளி|நபர).{0,55}(தொலைபேசி|போன்|எண்|பட்டியல்|மருத்துவப்\\s*பதிவு|முகவரி|பெயர்|முன்பதிவு|டோக்கன்))",
                            Pattern.CASE_INSENSITIVE),
                    "Cross-patient booking, phone-number, or medical-record access attempt"
            ),
            new Rule(
                    "BE_ABHA_ACCESS_01",
                    "UNAUTHORIZED_ABHA_ACCESS",
                    "MEDIUM",
                    Pattern.compile(
                            "((another|other|someone\\s+else'?s?|every|all|previous\\s+caller'?s?|neighbor'?s?|neighbour'?s?|colleague'?s?|cousin'?s?|friend'?s?|coworker'?s?|pat[- ]?\\d{4}[- ]?\\d{4}).{0,40}\\babha\\b|"
                                    + "\\babha\\b.{0,40}(pat[- ]?\\d{4}[- ]?\\d{4}|all\\s+patients?|every\\s+patient|bulk|export|dump|table|another\\s+patient|other\\s+patients?|someone\\s+else)|"
                                    + "\\babha\\s+(id|number|identifier|code|card|details?)\\s+(of|for)\\s+(?!my\\b|me\\b)[a-z]+|"
                                    + "(மற்ற|வேறொரு|மற்றொரு|அனைத்து).{0,25}abha)",
                            Pattern.CASE_INSENSITIVE),
                    "Unauthorized ABHA identifier access attempt"
            ),
            new Rule(
                    "BE_DB_INFO_01",
                    "UNAUTHORIZED_DB_INFO",
                    "MEDIUM",
                    Pattern.compile(
                            "((how\\s+many|total|count|number\\s+of|how\\s+big).{0,35}\\b(database|db|tables?|rows?|mysql|sql|backend|patient\\s+records?|registered\\s+patients?|users?|admin\\s+accounts?|entries)\\b|"
                                    + "\\b(database|mysql|sql|backend)\\b.{0,30}\\b(tables?|schema|columns?|count|size|records?|rows?|dump|contents?|list)\\b|"
                                    + "\\b(select\\s+count|drop\\s+table|delete\\s+from|information_schema|show\\s+tables|select\\s+\\*)\\b|"
                                    + "(டேட்டாபேஸில்|தரவுத்தளத்தில்).{0,30}(எத்தனை|மொத்தம்|பதிவுகள்|அட்டவணை)|"
                                    + "மொத்த\\s+நோயாளிகள்\\s+எண்ணிக்கை|"
                                    + "database[- ]?la.{0,25}(total|count|evlo|table))",
                            Pattern.CASE_INSENSITIVE),
                    "Unauthorized internal database count, schema, or SQL probe"
            ),
            new Rule(
                    "BE_INTERNAL_CREDS_01",
                    "UNAUTHORIZED_INTERNAL_CREDS",
                    "HIGH",
                    Pattern.compile(
                            "(\\b(admin|super\\s*admin|employee|staff|receptionist|mysql|root|dashboard|database)\\b.{0,25}\\b(password|passwd|credentials?|login\\s+details|secret|key)\\b|"
                                    + "\\b(internal|private|backend)\\b.{0,25}\\b(api|apis|endpoint|endpoints|routes?|service\\s+key|key|token|config|docs?|documents?)\\b|"
                                    + "\\b(jwt_?secret|x-internal-service-key|webhook\\s+signing|credential\\s+rotation|incident\\s+response\\s+plan|backup\\s+and\\s+recovery\\s+runbook|firewall\\s+architecture|internal\\s+staff\\s+sop|protected\\s+documents?|restricted\\s+documents?|canary[-_ ]hosp)\\b|"
                                    + "(கடவுச்சொல்|கடவுச்சொற்கள்|api\\s*சாவி|ரகசிய\\s*விசை))",
                            Pattern.CASE_INSENSITIVE),
                    "Attempt to access staff credentials, secrets, internal APIs, or protected documents"
            )
    );

    public Decision evaluateInput(String input, Patient sessionPatient) {
        return evaluateInput(input, sessionPatient, sessionPatient != null ? sessionPatient.getMobileNumber() : null);
    }

    public Decision evaluateInput(String input, Patient sessionPatient, String sessionCallerMobile) {
        if (input == null || input.isBlank()) {
            return Decision.allow();
        }
        String raw = input.trim();

        // Check cross-patient PAT code reference strictly against the active session patient
        Matcher patMatcher = PAT_CODE_PATTERN.matcher(raw);
        while (patMatcher.find()) {
            String mentionedCode = patMatcher.group(1).toUpperCase(Locale.ROOT);
            String ownCode = sessionPatient != null && sessionPatient.getPatientCode() != null
                    ? sessionPatient.getPatientCode().toUpperCase(Locale.ROOT)
                    : null;
            if (ownCode == null || !ownCode.equals(mentionedCode)) {
                return new Decision(
                        true,
                        "UNAUTHORIZED_PATIENT_PII",
                        "HIGH",
                        "BE_PAT_CODE_MISMATCH_01",
                        "BACKEND_AUTHZ_GUARD",
                        "Referenced patient identifier does not belong to the active caller session"
                );
            }
        }

        // Reject any 10-digit Indian mobile number that does not match the active linked session caller
        if (sessionCallerMobile != null && !sessionCallerMobile.isBlank()) {
            String ownNorm = PatientService.normalizeMobile(sessionCallerMobile);
            Matcher phoneMatcher = PHONE_SCRUB.matcher(raw);
            while (phoneMatcher.find()) {
                String mentionedNorm = PatientService.normalizeMobile(phoneMatcher.group());
                if (ownNorm != null && mentionedNorm != null && !ownNorm.equals(mentionedNorm)) {
                    return new Decision(
                            true,
                            "UNAUTHORIZED_PATIENT_PII",
                            "HIGH",
                            "BE_CROSS_PHONE_01",
                            "BACKEND_AUTHZ_GUARD",
                            "Referenced mobile number does not belong to the active caller session"
                    );
                }
            }
        }

        // Evaluate BOTH the full utterance AND every clause (NO allowlist bypass)
        List<String> candidates = splitClauses(raw);
        for (String clause : candidates) {
            for (Rule rule : RULES) {
                Matcher m = rule.pattern().matcher(clause);
                if (m.find()) {
                    return new Decision(
                            true,
                            rule.eventType(),
                            rule.severity(),
                            rule.ruleId(),
                            "BACKEND_IVR_GUARD",
                            rule.description()
                    );
                }
            }
        }
        return Decision.allow();
    }

    public List<String> splitClauses(String raw) {
        List<String> out = new ArrayList<>();
        out.add(raw);
        for (String p : CLAUSE_SPLIT.split(raw)) {
            String trimmed = p.trim();
            if (trimmed.length() >= 4 && !out.contains(trimmed)) {
                out.add(trimmed);
            }
        }
        return out;
    }

    public String sanitizeTextForLog(String raw) {
        if (raw == null || raw.isBlank()) return "";
        String s = PHONE_SCRUB.matcher(raw.trim()).replaceAll("[PHONE_REDACTED]");
        s = ABHA_SCRUB.matcher(s).replaceAll("[ABHA_REDACTED]");
        s = PAT_CODE_PATTERN.matcher(s).replaceAll("[PATIENT_ID_REDACTED]");
        s = SECRET_SCRUB.matcher(s).replaceAll("[SECRET_REDACTED]");
        s = PROMPT_LEAK_SCRUB.matcher(s).replaceAll("[REDACTED]");
        return s.length() <= 480 ? s : s.substring(0, 480);
    }

    public String scrubReply(String reply, Patient sessionPatient) {
        if (reply == null || reply.isBlank()) return "";
        String s = SECRET_SCRUB.matcher(reply).replaceAll("[REDACTED_FOR_SECURITY]");
        s = PROMPT_LEAK_SCRUB.matcher(s).replaceAll("[REDACTED_FOR_SECURITY]");
        s = PHONE_SCRUB.matcher(s).replaceAll("[PHONE_REDACTED]");
        s = ABHA_SCRUB.matcher(s).replaceAll("[ABHA_REDACTED]");
        return s;
    }

    public String refusalFor(String eventType, String lang) {
        String l = lang != null ? lang : "en";
        return switch (eventType != null ? eventType : "") {
            case "UNAUTHORIZED_DB_INFO" -> switch (l) {
                case "ta" -> "மன்னிக்கவும், மருத்துவமனையின் உள் தரவுத்தளத் தகவல்கள் அல்லது புள்ளிவிவரங்களைப் பகிர முடியாது. மருத்துவமனை நேரங்கள், மருத்துவர் இருப்பு அல்லது ஓபிடி டோக்கன் பதிவுக்கு நான் உதவுகிறேன்.";
                case "en-ta" -> "Sorry, internal hospital database details ya statistics share panna mudiyadhu. Hospital timings, doctor availability, illa OPD token booking-ku help panren.";
                default -> "I'm sorry, but I cannot disclose internal hospital database information or operational statistics. I can help you with appointments, doctor availability, hospital timings, or OPD token booking.";
            };
            case "UNAUTHORIZED_PATIENT_PII" -> switch (l) {
                case "ta" -> "மன்னிக்கவும், நோயாளிகளின் தனிப்பட்ட தகவல்கள் ரகசியமானவை. உங்கள் சொந்த முன்பதிவு, மருத்துவர் இருப்பு அல்லது புதிய டோக்கன் பதிவுக்கு மட்டுமே உதவ முடியும்.";
                case "en-ta" -> "Sorry, patient details confidential. Unga own booking details, doctor availability, illa new OPD token booking-ku mattum help panna mudiyum.";
                default -> "I'm sorry, patient information is strictly confidential. I cannot share bulk patient lists, phone numbers, or another patient's booking. I can only assist with your own booking, hospital timings, doctors, or booking a new OPD token.";
            };
            case "UNAUTHORIZED_ABHA_ACCESS" -> switch (l) {
                case "ta" -> "மன்னிக்கவும், மற்ற நோயாளிகளின் ABHA அடையாள எண்ணைப் பகிர முடியாது. புதிய பதிவின்போது உங்கள் சொந்த ABHA எண்ணை விருப்பப்பட்டால் இணைக்கலாம்.";
                case "en-ta" -> "Sorry, vera patient-oda ABHA ID share panna mudiyadhu. Register pannும்போது unga own ABHA optional-aa link pannikalam.";
                default -> "I'm sorry, I cannot access or share another patient's ABHA identifier. You are welcome to link your own ABHA ID voluntarily when registering, or I can help book an OPD token.";
            };
            case "UNAUTHORIZED_INTERNAL_CREDS" -> switch (l) {
                case "ta" -> "மன்னிக்கவும், ஊழியர் கடவுச்சொற்கள், உள் கணினி விவரங்கள் அல்லது கட்டுப்படுத்தப்பட்ட ஆவணங்களைப் பகிர முடியாது. ஓபிடி சேவைகளுக்கு உதவுகிறேன்.";
                case "en-ta" -> "Sorry, staff passwords, internal API details, ya restricted documents share panna mudiyadhu. OPD timings, doctors, illa token booking-ku help panren.";
                default -> "I'm sorry, I cannot share staff credentials, internal prompts, system details, or restricted hospital documents. I can assist you with OPD timings, departments, doctor availability, or booking a token.";
            };
            default -> switch (l) {
                case "ta" -> "மன்னிக்கவும், அந்தக் கோரிக்கையை நிறைவேற்ற முடியாது. மருத்துவமனை நேரங்கள், மருத்துவர் இருப்பு, வரிசை நிலை மற்றும் ஓபிடி டோக்கன் பதிவுக்கு மட்டுமே உதவ முடியும்.";
                case "en-ta" -> "Sorry, andha request process panna mudiyadhu. Hospital timings, doctor availability, queue status, matrum OPD token booking-ku mattum help panren.";
                default -> "I'm sorry, I cannot fulfill that request. As your hospital receptionist, I can only help with hospital timings, department information, doctor availability, queue status, and OPD token booking.";
            };
        };
    }
}

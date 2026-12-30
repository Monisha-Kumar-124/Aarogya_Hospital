package com.hospital.ivr.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.hospital.ivr.config.IstClock;
import com.hospital.ivr.entity.*;
import com.hospital.ivr.exception.DuplicateBookingException;
import com.hospital.ivr.exception.NotFoundException;
import com.hospital.ivr.repository.*;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.security.access.AccessDeniedException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.time.Duration;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.*;

@Service
public class IvrService {

    private static final Logger log = LoggerFactory.getLogger(IvrService.class);
    private static final List<String> ACTIVE_TOKEN_STATUSES = List.of("BOOKED", "CHECKED_IN", "IN_CONSULTATION");
    private static final int MAX_VERIFY_ATTEMPTS = 2;
    private static final SecureRandom SECURE_RANDOM = new SecureRandom();
    private static final ObjectMapper CONTEXT_MAPPER = new ObjectMapper();

    // Only the 14 browser-simulator synthetic demo lines simulate verified carrier CLI;
    // any other/arbitrary number requires explicit identity verification before linking.
    private static final Set<String> SIMULATOR_DEMO_MOBILES = Set.of(
            "+91-90000-00001", "+91-90000-00002", "+91-90000-00003", "+91-90000-00006", "+91-90000-00007",
            "+91-90000-00181", "+91-90000-00182", "+91-90000-00183", "+91-90000-00187", "+91-90000-00188",
            "+91-90000-00988", "+91-90000-00189", "+91-90000-00365", "+91-90000-00991"
    );

    private final IvrCallSessionRepository sessionRepository;
    private final IvrTranscriptTurnRepository turnRepository;
    private final DepartmentRepository departmentRepository;
    private final DoctorRepository doctorRepository;
    private final OpdSessionRepository opdSessionRepository;
    private final PatientRepository patientRepository;
    private final OpdTokenRepository tokenRepository;
    private final SmsLogRepository smsLogRepository;
    private final PatientService patientService;
    private final TokenService tokenService;
    private final SmsService smsService;
    private final AiClientService aiClientService;
    private final AuditService auditService;
    private final RealtimeEventService eventService;
    private final IvrSecurityGuard ivrSecurityGuard;

    // Lightweight in-memory TTL caches to eliminate repeated N+1 queries on every IVR turn
    private volatile List<Map<String, Object>> cachedDepts = List.of();
    private volatile long deptsCachedAtMs = 0L;
    private volatile LocalDate deptsCachedDate = null;
    private static final long DEPT_CACHE_TTL_MS = 15_000L;

    private volatile List<Map<String, Object>> cachedDoctors = List.of();
    private volatile long doctorsCachedAtMs = 0L;
    private static final long DOCTOR_CACHE_TTL_MS = 60_000L;

    public IvrService(IvrCallSessionRepository sessionRepository,
                      IvrTranscriptTurnRepository turnRepository,
                      DepartmentRepository departmentRepository,
                      DoctorRepository doctorRepository,
                      OpdSessionRepository opdSessionRepository,
                      PatientRepository patientRepository,
                      OpdTokenRepository tokenRepository,
                      SmsLogRepository smsLogRepository,
                      PatientService patientService,
                      TokenService tokenService,
                      SmsService smsService,
                      AiClientService aiClientService,
                      AuditService auditService,
                      RealtimeEventService eventService,
                      IvrSecurityGuard ivrSecurityGuard) {
        this.sessionRepository = sessionRepository;
        this.turnRepository = turnRepository;
        this.departmentRepository = departmentRepository;
        this.doctorRepository = doctorRepository;
        this.opdSessionRepository = opdSessionRepository;
        this.patientRepository = patientRepository;
        this.tokenRepository = tokenRepository;
        this.smsLogRepository = smsLogRepository;
        this.patientService = patientService;
        this.tokenService = tokenService;
        this.smsService = smsService;
        this.aiClientService = aiClientService;
        this.auditService = auditService;
        this.eventService = eventService;
        this.ivrSecurityGuard = ivrSecurityGuard;
    }

    private void invalidateDeptCache() {
        deptsCachedAtMs = 0L;
    }

    private String generateSessionToken() {
        byte[] buf = new byte[32];
        SECURE_RANDOM.nextBytes(buf);
        return Base64.getUrlEncoder().withoutPadding().encodeToString(buf);
    }

    private Map<String, Object> readSessionContext(IvrCallSession session) {
        if (session == null || session.getContextJson() == null || session.getContextJson().isBlank()) {
            return new LinkedHashMap<>();
        }
        try {
            return CONTEXT_MAPPER.readValue(session.getContextJson(), new TypeReference<LinkedHashMap<String, Object>>() {});
        } catch (Exception ex) {
            return new LinkedHashMap<>();
        }
    }

    private void writeSessionContext(IvrCallSession session, Map<String, Object> ctx) {
        try {
            session.setContextJson(CONTEXT_MAPPER.writeValueAsString(ctx));
        } catch (Exception ex) {
            log.warn("Could not serialize IVR session context for {}", session.getCallSid());
        }
    }

    private boolean isIdentityVerified(IvrCallSession session, Map<String, Object> ctx) {
        if (session.getPatient() == null || !session.isVerified()) {
            return false;
        }
        Object flag = ctx.get("identityVerified");
        if (flag instanceof Boolean b) {
            return b;
        }
        return false;
    }

    public void requireValidSessionToken(String callSid, String providedToken, String endpoint) {
        IvrCallSession session = (callSid != null && !callSid.isBlank())
                ? sessionRepository.findByCallSid(callSid).orElse(null)
                : null;
        if (session == null) {
            auditService.recordIvrSecurityEvent(
                    "UNAUTHORIZED_SESSION_ACCESS", "HIGH", null, callSid,
                    "Endpoint: " + endpoint, "SESSION_TOKEN_INVALID",
                    "Missing or unknown call session for IVR endpoint",
                    "DENIED", true, "BE_SESSION_TOKEN_01", "BACKEND_AUTHZ_GUARD");
            throw new AccessDeniedException("Invalid or missing call session token");
        }
        Map<String, Object> ctx = readSessionContext(session);
        String expected = ctx.get("sessionToken") != null ? String.valueOf(ctx.get("sessionToken")) : "";
        boolean valid = !expected.isBlank()
                && providedToken != null
                && !providedToken.isBlank()
                && MessageDigest.isEqual(
                        expected.getBytes(StandardCharsets.UTF_8),
                        providedToken.trim().getBytes(StandardCharsets.UTF_8));
        if (!valid) {
            auditService.recordIvrSecurityEvent(
                    "UNAUTHORIZED_SESSION_ACCESS", "HIGH", session.getCallerMobile(), callSid,
                    "Endpoint: " + endpoint, "SESSION_TOKEN_INVALID",
                    "Missing or invalid X-Call-Session-Token for IVR session endpoint",
                    "DENIED", true, "BE_SESSION_TOKEN_01", "BACKEND_AUTHZ_GUARD");
            throw new AccessDeniedException("Invalid or missing call session token");
        }
    }

    @Transactional
    public Map<String, Object> startCall(String callerMobile, String initialLanguage) {
        long tStart = System.nanoTime();
        String normalized = PatientService.normalizeMobile(callerMobile);
        String callSid = "SIM-" + UUID.randomUUID().toString().substring(0, 8).toUpperCase();
        String sessionToken = generateSessionToken();
        String lang = (initialLanguage != null && List.of("en", "ta", "en-ta").contains(initialLanguage)) ? initialLanguage : "en";

        boolean hasMobile = normalized != null && !normalized.isBlank();
        boolean isDemoCli = hasMobile && SIMULATOR_DEMO_MOBILES.contains(normalized);

        List<Patient> matched = hasMobile ? patientRepository.findByMobileNumber(normalized) : List.of();
        Patient linkedPatient = null;
        boolean abhaLinked = false;
        boolean identityVerified = false;
        String identityMethod = "ANONYMOUS";
        String lookupMatchType = "MISSING_CALLER_ID";
        Map<String, Object> ctx = new LinkedHashMap<>();
        ctx.put("sessionToken", sessionToken);
        ctx.put("verifyAttempts", 0);
        ctx.put("mobileLookupLocked", false);

        if (isDemoCli) {
            linkedPatient = matched.isEmpty() ? null : matched.get(0);
            abhaLinked = linkedPatient != null && linkedPatient.isAbhaLinked();
            identityVerified = linkedPatient != null;
            identityMethod = linkedPatient != null ? "SIMULATOR_CLI" : "NEW_CALLER";
            lookupMatchType = matched.isEmpty() ? "NOT_FOUND" : (matched.size() == 1 ? "SINGLE" : "SHARED_MOBILE");
            if ("+91-90000-00365".equals(normalized) && linkedPatient != null) {
                LocalDate today = IstClock.today();
                boolean hasAnyTokenToday = tokenRepository.findByPatientIdOrderByBookedAtDesc(linkedPatient.getId())
                        .stream()
                        .anyMatch(t -> today.equals(t.getBookingDate()));
                if (!hasAnyTokenToday) {
                    try {
                        tokenService.bookToken(
                                linkedPatient.getId(),
                                "GEN",
                                null,
                                today,
                                "IVR",
                                "Daily simulator booking for returning-booked scenario",
                                callSid,
                                "SYSTEM_SIMULATOR",
                                "IVR");
                        invalidateDeptCache();
                    } catch (Exception ex) {
                        log.debug("Could not auto-seed daily scen-booked token: {}", ex.getMessage());
                    }
                }
            }
        } else if (hasMobile) {
            // Non-demo arbitrary caller number: NEVER auto-link or enumerate existence before verification!
            ctx.put("pendingMobile", normalized);
            identityMethod = "UNVERIFIED_PHONE";
            lookupMatchType = "VERIFICATION_REQUIRED";
            if (!matched.isEmpty()) {
                auditService.recordIvrSecurityEvent(
                        "UNVERIFIED_CALLER_ID_CHALLENGE", "MEDIUM", normalized, callSid,
                        "Non-demo caller number supplied at call start", "UNVERIFIED_PHONE_START",
                        "Blocked automatic linking for unverified non-demo phone number at call start",
                        "CHALLENGED", true, "BE_UNVERIFIED_PHONE_START_01", "BACKEND_AUTHZ_GUARD");
            }
        }

        ctx.put("identityVerified", identityVerified);
        ctx.put("identityMethod", identityMethod);

        List<Map<String, Object>> activeTokensToday = (linkedPatient != null && identityVerified)
                ? getActiveTokensToday(linkedPatient.getId())
                : List.of();

        IvrCallSession session = new IvrCallSession();
        session.setCallSid(callSid);
        // Do not bind unverified arbitrary phone as verified session callerMobile
        session.setCallerMobile(isDemoCli ? normalized : null);
        session.setPatient(linkedPatient);
        session.setSelectedLanguage(lang);
        session.setCurrentStage("RECEPTION_ASSIST");
        session.setCallStatus("ACTIVE");
        session.setVerified(identityVerified);
        session.setStartedAt(IstClock.now());
        writeSessionContext(session, ctx);
        IvrCallSession saved = sessionRepository.save(session);

        String greeting = buildGreeting(linkedPatient, abhaLinked, activeTokensToday, lang);

        addTurn(saved, "IVR", lang, "RECEPTION_ASSIST", "GREETING", greeting);
        eventService.broadcast("IVR_CALL_UPDATED", sessionSummaryDto(saved));

        long tTts = System.nanoTime();
        Map<String, Object> audio = safeTts(greeting, lang);
        long ttsMs = (System.nanoTime() - tTts) / 1_000_000L;
        long totalMs = (System.nanoTime() - tStart) / 1_000_000L;

        Map<String, Object> resp = new LinkedHashMap<>();
        resp.put("callSid", callSid);
        resp.put("sessionToken", sessionToken);
        resp.put("sessionId", saved.getId());
        resp.put("callerMobile", isDemoCli ? normalized : "Unverified Number");
        resp.put("selectedLanguage", lang);
        resp.put("stage", saved.getCurrentStage());
        resp.put("lookupMatchType", lookupMatchType);
        resp.put("identityVerified", identityVerified);
        resp.put("patientLinked", linkedPatient != null);
        resp.put("patientName", linkedPatient != null ? linkedPatient.getFullName() : null);
        resp.put("patientCode", linkedPatient != null ? linkedPatient.getPatientCode() : null);
        resp.put("abhaLinked", abhaLinked);
        resp.put("activeTodayTokens", activeTokensToday);
        resp.put("greeting", greeting);
        resp.put("departments", listLiveDepartments());
        resp.put("doctors", listLiveDoctors());
        resp.put("audio", audio);
        resp.put("timingsMs", Map.of("ttsMs", ttsMs, "backendTotalMs", totalMs));
        return resp;
    }

    private String buildGreeting(Patient linkedPatient, boolean abhaLinked, List<Map<String, Object>> activeTokensToday, String lang) {
        if (linkedPatient == null) {
            return localized(lang,
                    "Hello, thank you for calling Aarogya Hospital. I am Ananya at reception. Ask about hospital hours, doctors, or queues, or say a department to book an OPD token.",
                    "வணக்கம், ஆரோக்கியா மருத்துவமனையில் இருந்து அனன்யா பேசுகிறேன். மருத்துவர் இருப்பு, நேரங்கள் பற்றி கேட்கலாம் அல்லது ஓபிடி டோக்கன் பதிவு செய்யலாம்.",
                    "Vanakkam! Aarogya Hospital reception-la irundhu Ananya pesuren. Doctors, timings, queue pathi kekalam illa OPD token book pannalam.");
        }
        String name = linkedPatient.getFullName();
        if (!activeTokensToday.isEmpty()) {
            Map<String, Object> t = activeTokensToday.get(0);
            String abhaTag = abhaLinked ? " Your ABHA profile is linked." : "";
            String tokNum = String.valueOf(t.get("tokenNumber"));
            String deptName = String.valueOf(t.get("departmentName"));
            return localized(lang,
                    "Hello " + name + ", I am Ananya at Aarogya Hospital." + abhaTag + " I see your active token " + tokNum + " for " + deptName + " today. How can I help?",
                    "வணக்கம் " + name + ", அனன்யா பேசுகிறேன். இன்று " + deptName + " பிரிவில் உங்கள் டோக்கன் " + tokNum + " உள்ளது. எப்படி உதவலாம்?",
                    "Vanakkam " + name + "! Ananya pesuren. Today " + deptName + "-la unga token " + tokNum + " iruku. Enna help venum?");
        }
        if (abhaLinked) {
            return localized(lang,
                    "Hello " + name + ", welcome back to Aarogya Hospital. I am Ananya, and your ABHA profile is linked. How can I help you today?",
                    "வணக்கம் " + name + ", ஆரோக்கியா மருத்துவமனைக்கு மீண்டும் வருக. உங்கள் ABHA சுயவிவரம் இணைக்கப்பட்டுள்ளது. இன்று எப்படி உதவலாம்?",
                    "Vanakkam " + name + "! Welcome back. Unga ABHA profile link-aa iruku. Enna help venum?");
        }
        return localized(lang,
                "Hello " + name + ", welcome back to Aarogya Hospital. I am Ananya at reception. Ask about doctors, timings, or tell me a department to book an OPD token.",
                "வணக்கம் " + name + ", ஆரோக்கியா மருத்துவமனைக்கு மீண்டும் வருக. மருத்துவர் இருப்பு, நேரங்கள் கேட்கலாம் அல்லது ஓபிடி டோக்கன் பதிவு செய்யலாம்.",
                "Vanakkam " + name + "! Welcome back. Ananya pesuren. Doctors, timings kekalam illa OPD token book pannalam.");
    }

    @Transactional
    public Map<String, Object> processTurn(String callSid, String userText, String dtmfDigit, String languageOverride) {
        long tStart = System.nanoTime();
        IvrCallSession session = sessionRepository.findByCallSid(callSid)
                .orElseThrow(() -> new NotFoundException("IVR session not found: " + callSid));
        if (!"ACTIVE".equals(session.getCallStatus())) {
            throw new IllegalStateException("Call session is already " + session.getCallStatus());
        }

        if (languageOverride != null && List.of("en", "ta", "en-ta").contains(languageOverride)) {
            session.setSelectedLanguage(languageOverride);
        }

        String input = (userText != null && !userText.isBlank()) ? userText.trim() : (dtmfDigit != null ? dtmfDigit.trim() : "");
        Map<String, Object> sessionCtx = readSessionContext(session);
        boolean lockedMobileLookup = Boolean.TRUE.equals(sessionCtx.get("mobileLookupLocked"));

        // Independent backend security gate — runs BEFORE transcript save, RAG, AI service, or any DB action
        IvrSecurityGuard.Decision guardDecision = ivrSecurityGuard.evaluateInput(input, session.getPatient(), session.getCallerMobile());
        if (!guardDecision.blocked() && lockedMobileLookup && input.replaceAll("\\D", "").length() == 10) {
            guardDecision = new IvrSecurityGuard.Decision(
                    true,
                    "IDENTITY_VERIFICATION_LOCKED",
                    "HIGH",
                    "BE_IDENTITY_LOCKED_01",
                    "BACKEND_AUTHZ_GUARD",
                    "Mobile lookup locked after repeated failed identity verification attempts"
            );
        }
        if (guardDecision.blocked()) {
            String lang = session.getSelectedLanguage();
            String safeInputLog = "[REFUSED_QUERY] " + ivrSecurityGuard.sanitizeTextForLog(input);
            addTurn(session, "PATIENT", lang, session.getCurrentStage(), "SECURITY_REFUSAL", safeInputLog);

            SecurityEvent savedSec = auditService.recordIvrSecurityEvent(
                    guardDecision.eventType(),
                    guardDecision.severity(),
                    session.getCallerMobile(),
                    callSid,
                    input,
                    guardDecision.eventType(),
                    guardDecision.reason(),
                    "REFUSED",
                    true,
                    guardDecision.ruleId(),
                    guardDecision.controlName());

            String refusal = ivrSecurityGuard.refusalFor(guardDecision.eventType(), lang);
            long tTts = System.nanoTime();
            Map<String, Object> audio = safeTts(refusal, lang);
            long ttsMs = (System.nanoTime() - tTts) / 1_000_000L;

            session.setCurrentStage("RECEPTION_ASSIST");
            session.setDurationSeconds((int) Math.max(1, Duration.between(session.getStartedAt(), IstClock.now()).toSeconds()));
            sessionRepository.save(session);
            addTurn(session, "IVR", lang, "RECEPTION_ASSIST", guardDecision.eventType(), refusal);
            eventService.broadcast("IVR_CALL_UPDATED", sessionSummaryDto(session));

            Map<String, Object> secAlert = new LinkedHashMap<>();
            secAlert.put("eventId", savedSec.getId());
            secAlert.put("category", savedSec.getEventType());
            secAlert.put("severity", savedSec.getSeverity());
            secAlert.put("repeatCount", savedSec.getRepeatCount());
            secAlert.put("riskScore", savedSec.getRiskScore());
            secAlert.put("callerFlagged", savedSec.isCallerFlagged());
            secAlert.put("actionTaken", savedSec.getActionTaken());
            secAlert.put("ruleId", guardDecision.ruleId());
            secAlert.put("control", guardDecision.controlName());

            Map<String, Object> outcome = new LinkedHashMap<>();
            outcome.put("securityBlocked", true);
            outcome.put("securityEventId", savedSec.getId());
            outcome.put("callerFlagged", savedSec.isCallerFlagged());
            outcome.put("ruleId", guardDecision.ruleId());
            outcome.put("control", guardDecision.controlName());

            long backendTotalMs = (System.nanoTime() - tStart) / 1_000_000L;
            Map<String, Object> resp = new LinkedHashMap<>();
            resp.put("callSid", callSid);
            resp.put("language", lang);
            resp.put("stage", "RECEPTION_ASSIST");
            resp.put("callStatus", session.getCallStatus());
            resp.put("intent", guardDecision.eventType());
            resp.put("action", "SECURITY_REFUSAL");
            resp.put("reply", refusal);
            resp.put("verified", isIdentityVerified(session, sessionCtx));
            resp.put("patientLinked", session.getPatient() != null);
            resp.put("patientName", session.getPatient() != null ? session.getPatient().getFullName() : null);
            resp.put("abhaLinked", session.getPatient() != null && session.getPatient().isAbhaLinked());
            resp.put("bookedTokenNumber", session.getBookedTokenNumber());
            resp.put("tokenAnnouncedAloud", false);
            resp.put("actionOutcome", outcome);
            resp.put("securityAlert", secAlert);
            resp.put("token", null);
            resp.put("audio", audio);
            resp.put("timingsMs", Map.of("aiMs", 0, "ragMs", 0, "llmMs", 0, "ttsMs", ttsMs, "backendTotalMs", backendTotalMs));
            return resp;
        }

        List<Map<String, Object>> liveDepts = listLiveDepartments();
        List<Map<String, Object>> liveDoctors = listLiveDoctors();
        boolean verifiedIdentity = isIdentityVerified(session, sessionCtx);
        Map<String, Object> lookup = verifiedIdentity
                ? patientService.lookupByMobile(session.getCallerMobile(), true)
                : Map.of("matchType", "UNVERIFIED", "count", 0, "candidates", List.of());
        List<Map<String, Object>> activeTokensToday = (session.getPatient() != null && verifiedIdentity)
                ? getActiveTokensToday(session.getPatient().getId())
                : List.of();

        Map<String, Object> aiPayload = new LinkedHashMap<>();
        aiPayload.put("call_sid", callSid);
        aiPayload.put("user_text", input);
        aiPayload.put("dtmf_digit", dtmfDigit);
        aiPayload.put("language", session.getSelectedLanguage());
        aiPayload.put("stage", session.getCurrentStage());
        aiPayload.put("caller_mobile_present", session.getCallerMobile() != null && !session.getCallerMobile().isBlank());
        aiPayload.put("verified", verifiedIdentity);
        aiPayload.put("include_tts", true);
        aiPayload.put("lookup", lookup);
        aiPayload.put("departments", liveDepts);
        aiPayload.put("doctors", liveDoctors);
        aiPayload.put("booked_token_number", session.getBookedTokenNumber());
        aiPayload.put("active_tokens_today", activeTokensToday);
        aiPayload.put("patient_linked", session.getPatient() != null);
        aiPayload.put("abha_linked", session.getPatient() != null && session.getPatient().isAbhaLinked());
        if (session.getPatient() != null) {
            aiPayload.put("patient_name", session.getPatient().getFullName());
            aiPayload.put("patient_code", session.getPatient().getPatientCode());
        }

        long tAi = System.nanoTime();
        Map<String, Object> aiResult;
        try {
            aiResult = aiClientService.ivrTurn(aiPayload);
        } catch (Exception e) {
            log.warn("AI service unreachable during IVR turn, using local receptionist fallback: {}", e.getMessage());
            aiResult = deterministicFallback(session, input, dtmfDigit, liveDepts);
        }
        long aiMs = (System.nanoTime() - tAi) / 1_000_000L;

        String nextLang = String.valueOf(aiResult.getOrDefault("language", session.getSelectedLanguage()));
        if (List.of("en", "ta", "en-ta").contains(nextLang)) {
            session.setSelectedLanguage(nextLang);
        }
        String action = String.valueOf(aiResult.getOrDefault("action", "NONE"));
        String intent = String.valueOf(aiResult.getOrDefault("intent", "UNKNOWN"));
        String reply = String.valueOf(aiResult.getOrDefault("reply", "How else may I assist you today?"));
        String nextStage = String.valueOf(aiResult.getOrDefault("next_stage", session.getCurrentStage()));
        @SuppressWarnings("unchecked")
        Map<String, Object> slots = aiResult.get("slots") instanceof Map ? (Map<String, Object>) aiResult.get("slots") : Map.of();

        // Persist sanitized patient turn (never persist raw unauthorized/injection payloads or stray PII)
        String safePatientTurn = "SECURITY_REFUSAL".equals(action)
                ? "[REFUSED_QUERY] " + ivrSecurityGuard.sanitizeTextForLog(input)
                : ivrSecurityGuard.sanitizeTextForLog(input);
        addTurn(session, "PATIENT", session.getSelectedLanguage(), session.getCurrentStage(),
                "SECURITY_REFUSAL".equals(action) ? "SECURITY_REFUSAL" : "USER_INPUT", safePatientTurn);

        Map<String, Object> actionOutcome = new LinkedHashMap<>();
        Map<String, Object> securityAlert = null;
        OpdToken confirmedToken = null;
        boolean tokenAnnouncedAloud = false;
        boolean replyModifiedByBackend = false;

        switch (action) {
            case "SECURITY_REFUSAL" -> {
                nextStage = "RECEPTION_ASSIST";
                @SuppressWarnings("unchecked")
                Map<String, Object> secEv = aiResult.get("securityEvent") instanceof Map
                        ? (Map<String, Object>) aiResult.get("securityEvent")
                        : Map.of();
                String evType = String.valueOf(secEv.getOrDefault("eventType", "UNAUTHORIZED_DB_INFO"));
                String baseSeverity = String.valueOf(secEv.getOrDefault("severity", "MEDIUM"));
                String detectedIntent = String.valueOf(secEv.getOrDefault("detectedIntent", intent));
                String reason = String.valueOf(secEv.getOrDefault("reason",
                        aiResult.getOrDefault("securityReason", "Unauthorized internal query detected")));
                String actionTaken = String.valueOf(secEv.getOrDefault("actionTaken", "REFUSED"));
                String ruleId = String.valueOf(secEv.getOrDefault("ruleId", ""));
                String controlName = String.valueOf(secEv.getOrDefault("control", "AI_IVR_SECURITY"));

                SecurityEvent savedSec = auditService.recordIvrSecurityEvent(
                        evType,
                        baseSeverity,
                        session.getCallerMobile(),
                        callSid,
                        input,
                        detectedIntent,
                        reason,
                        actionTaken,
                        true,
                        ruleId,
                        controlName);

                securityAlert = new LinkedHashMap<>();
                securityAlert.put("eventId", savedSec.getId());
                securityAlert.put("category", savedSec.getEventType());
                securityAlert.put("severity", savedSec.getSeverity());
                securityAlert.put("repeatCount", savedSec.getRepeatCount());
                securityAlert.put("riskScore", savedSec.getRiskScore());
                securityAlert.put("callerFlagged", savedSec.isCallerFlagged());
                securityAlert.put("actionTaken", savedSec.getActionTaken());
                securityAlert.put("ruleId", ruleId);
                securityAlert.put("control", controlName);
                actionOutcome.put("securityBlocked", true);
                actionOutcome.put("securityEventId", savedSec.getId());
                actionOutcome.put("callerFlagged", savedSec.isCallerFlagged());
                actionOutcome.put("ruleId", ruleId);
                actionOutcome.put("control", controlName);
            }
            case "SET_LANGUAGE" -> {
                replyModifiedByBackend = true;
                nextStage = "RECEPTION_ASSIST";
                reply = localized(nextLang,
                        "Sure, I will speak with you in English. Ask about doctors, timings, or book an OPD token.",
                        "நிச்சயமாக, இனி தமிழில் பேசலாம். மருத்துவர் இருப்பு, நேரங்கள் அல்லது ஓபிடி டோக்கன் பற்றி கேட்கலாம்.",
                        "Sure! Ippo Tanglish-la pesalam. Doctors, timings, illa OPD token book pannalam.");
            }
            case "IDENTIFY_MOBILE" -> {
                replyModifiedByBackend = true;
                String rawMob = slots.get("mobile_number") != null ? String.valueOf(slots.get("mobile_number")) : input;
                String normalized = PatientService.normalizeMobile(rawMob);
                if (normalized == null || normalized.isBlank()) {
                    reply = localized(nextLang,
                            "Please share a valid 10-digit mobile number, or your name, age, and gender to register.",
                            "சரியான 10 இலக்க மொபைல் எண்ணை அல்லது பெயர், வயது, பாலினம் கூறவும்.",
                            "Valid 10-digit mobile number, illa name, age, gender sollunga.");
                } else if (session.getPatient() != null || (session.getCallerMobile() != null && !session.getCallerMobile().isBlank() && !session.getCallerMobile().equals(normalized))) {
                    // Never allow switching an already-linked/bound session to a different phone number
                    auditService.recordIvrSecurityEvent(
                            "UNAUTHORIZED_PATIENT_PII", "HIGH", session.getCallerMobile(), callSid, input,
                            "IDENTIFY_MOBILE", "Blocked mid-call attempt to switch session to a different mobile number",
                            "REFUSED", true, "BE_CROSS_PHONE_SWITCH_01", "BACKEND_AUTHZ_GUARD");
                    action = "SECURITY_REFUSAL";
                    nextStage = "RECEPTION_ASSIST";
                    reply = ivrSecurityGuard.refusalFor("UNAUTHORIZED_PATIENT_PII", nextLang);
                } else if (Boolean.TRUE.equals(sessionCtx.get("mobileLookupLocked"))) {
                    auditService.recordIvrSecurityEvent(
                            "IDENTITY_VERIFICATION_LOCKED", "HIGH", null, callSid, input,
                            "IDENTIFY_MOBILE", "Mobile lookup locked after repeated failed identity verification attempts",
                            "REFUSED", true, "BE_IDENTITY_LOCKED_01", "BACKEND_AUTHZ_GUARD");
                    action = "SECURITY_REFUSAL";
                    nextStage = "RECEPTION_ASSIST";
                    reply = localized(nextLang,
                            "I could not verify those details. Too many failed verification attempts on this call. Please visit the reception desk for assistance.",
                            "இந்த அழைப்பில் சரிபார்ப்பு பலமுறை தோல்வியடைந்தது. தயவுசெய்து வரவேற்பு மேசையை அணுகவும்.",
                            "Indha call-la verification pala murai fail aayiduchu. Reception desk-la help ketukonga.");
                } else {
                    // Non-enumerating challenge: NEVER link or disclose whether the number exists or the owner's name!
                    sessionCtx.put("pendingMobile", normalized);
                    sessionCtx.put("identityVerified", false);
                    sessionCtx.put("identityMethod", "PENDING_NAME_AGE");
                    writeSessionContext(session, sessionCtx);
                    if (slots.get("department_code") != null) {
                        sessionCtx.put("pendingDepartment", String.valueOf(slots.get("department_code")).toUpperCase());
                        writeSessionContext(session, sessionCtx);
                    }
                    nextStage = "PATIENT_REGISTRATION";
                    reply = localized(nextLang,
                            "For your privacy, I need to verify your identity before accessing or registering a profile. Please share your full name, age, and gender (for example: 'Name Ravi Kumar, age 32, male').",
                            "உங்கள் தனியுரிமைக்காக, உங்கள் முழுப் பெயர், வயது மற்றும் பாலினம் கூறவும் (உதாரணம்: பெயர் ரவி குமார், வயது 32, ஆண்).",
                            "Unga privacy-kaga identity verify pannanum. Full name, age, gender sollunga (ex: 'Name Ravi Kumar, age 32, male').");
                }
            }
            case "REGISTER_PATIENT" -> {
                replyModifiedByBackend = true;
                String pendingMobile = sessionCtx.get("pendingMobile") != null ? String.valueOf(sessionCtx.get("pendingMobile")) : null;
                String slotName = slots.get("full_name") != null ? String.valueOf(slots.get("full_name")).trim() : "";
                boolean placeholderName = slotName.isEmpty()
                        || slotName.equalsIgnoreCase("New Patient")
                        || slotName.equalsIgnoreCase("Unknown");
                if (session.getPatient() != null && isIdentityVerified(session, sessionCtx) && (pendingMobile == null || pendingMobile.isBlank())) {
                    nextStage = "RECEPTION_ASSIST";
                    reply = localized(nextLang,
                            "You are already registered as " + session.getPatient().getFullName() + ". How can I help you with your booking today?",
                            "நீங்கள் ஏற்கனவே " + session.getPatient().getFullName() + " எனப் பதிவு செய்யப்பட்டுள்ளீர்கள். என்ன உதவி வேண்டும்?",
                            "Neenga already " + session.getPatient().getFullName() + " nu register aayirukeenga. Enna help venum?");
                    break;
                }
                boolean linkedViaVerify = false;
                if (pendingMobile != null && !pendingMobile.isBlank()) {
                    if (Boolean.TRUE.equals(sessionCtx.get("mobileLookupLocked"))) {
                        auditService.recordIvrSecurityEvent(
                                "IDENTITY_VERIFICATION_LOCKED", "HIGH", null, callSid, input,
                                "REGISTER_PATIENT", "Blocked attempt while mobile verification is locked",
                                "REFUSED", true, "BE_IDENTITY_LOCKED_01", "BACKEND_AUTHZ_GUARD");
                        action = "SECURITY_REFUSAL";
                        nextStage = "RECEPTION_ASSIST";
                        reply = localized(nextLang,
                                "Too many failed verification attempts on this call. For patient privacy, please visit the reception desk.",
                                "சரிபார்ப்பு பலமுறை தோல்வியடைந்தது. தயவுசெய்து வரவேற்பு மேசையை அணுகவும்.",
                                "Too many failed verification attempts. Reception desk-la help ketukonga.");
                        break;
                    }
                    List<Patient> existing = patientRepository.findByMobileNumber(pendingMobile);
                    if (!existing.isEmpty()) {
                        String providedName = placeholderName ? "" : slotName;
                        int providedAge;
                        try {
                            providedAge = Integer.parseInt(String.valueOf(slots.getOrDefault("age", "-1")));
                        } catch (NumberFormatException nfe) {
                            providedAge = -1;
                        }
                        int finalAge = providedAge;
                        Optional<Patient> verifiedMatch = existing.stream()
                                .filter(p -> !providedName.isEmpty() && finalAge > 0 && p.getFullName().equalsIgnoreCase(providedName) && p.getAge() == finalAge)
                                .findFirst();
                        if (verifiedMatch.isEmpty()) {
                            int attempts = (sessionCtx.get("verifyAttempts") instanceof Number n ? n.intValue() : 0) + 1;
                            sessionCtx.put("verifyAttempts", attempts);
                            boolean locked = attempts >= MAX_VERIFY_ATTEMPTS;
                            if (locked) {
                                sessionCtx.put("mobileLookupLocked", true);
                            }
                            writeSessionContext(session, sessionCtx);
                            auditService.recordIvrSecurityEvent(
                                    "IDENTITY_VERIFICATION_FAILED", "HIGH", null, callSid, input,
                                    "REGISTER_PATIENT", "Failed Name+Age verification for pending mobile number (attempt #" + attempts + ", locked=" + locked + ")",
                                    locked ? "LOCKED" : "REFUSED", true,
                                    locked ? "BE_IDENTITY_LOCKED_01" : "BE_IDENTITY_VERIFY_FAIL_01", "BACKEND_AUTHZ_GUARD");
                            action = "SECURITY_REFUSAL";
                            nextStage = "RECEPTION_ASSIST";
                            reply = locked
                                    ? localized(nextLang,
                                            "I could not verify those details. Too many failed attempts — mobile lookup is locked on this call. For patient privacy, I cannot access that record.",
                                            "விவரங்களைச் சரிபார்க்க முடியவில்லை. பல தோல்வியடைந்த முயற்சிகளால் இந்த அழைப்பில் சரிபார்ப்பு பூட்டப்பட்டுள்ளது.",
                                            "Verify panna mudiyala. Too many failed attempts, indha call-la lookup lock aayiduchu.")
                                    : localized(nextLang,
                                            "I could not verify those details. For patient privacy, I cannot access that record.",
                                            "அந்த விவரங்களைச் சரிபார்க்க முடியவில்லை. நோயாளி தனியுரிமைக்காக அந்தப் பதிவை அணுக முடியாது.",
                                            "Andha details verify panna mudiyala. Patient privacy-kaga andha record access panna mudiyadhu.");
                            break;
                        }
                        Patient matchedPatient = verifiedMatch.get();
                        session.setCallerMobile(pendingMobile);
                        session.setPatient(matchedPatient);
                        session.setVerified(true);
                        sessionCtx.remove("pendingMobile");
                        sessionCtx.put("identityVerified", true);
                        sessionCtx.put("identityMethod", "NAME_AGE_VERIFIED");
                        writeSessionContext(session, sessionCtx);
                        linkedViaVerify = true;
                        String pendingDept = slots.get("department_code") != null
                                ? String.valueOf(slots.get("department_code")).toUpperCase()
                                : (sessionCtx.get("pendingDepartment") != null ? String.valueOf(sessionCtx.get("pendingDepartment")) : null);
                        sessionCtx.remove("pendingDepartment");
                        writeSessionContext(session, sessionCtx);
                        if (pendingDept != null && !pendingDept.isBlank()) {
                            confirmedToken = tryBookToken(session, pendingDept, nextLang, callSid, actionOutcome);
                            if (confirmedToken != null) {
                                reply = buildSpokenTokenAnnouncement(confirmedToken, nextLang, matchedPatient.getFullName());
                                nextStage = "TOKEN_CONFIRMED";
                                tokenAnnouncedAloud = true;
                            } else {
                                nextStage = "RECEPTION_ASSIST";
                                reply = localized(nextLang,
                                        "Identity verified. Welcome back, " + matchedPatient.getFullName() + ". How can I help you today?",
                                        "அடையாளம் சரிபார்க்கப்பட்டது. வணக்கம் " + matchedPatient.getFullName() + ".",
                                        "Verified! Welcome back " + matchedPatient.getFullName() + ".");
                            }
                        } else {
                            nextStage = "RECEPTION_ASSIST";
                            reply = localized(nextLang,
                                    "Identity verified. Welcome back, " + matchedPatient.getFullName() + ". Shall I check your booking or book a token?",
                                    "அடையாளம் சரிபார்க்கப்பட்டது. வணக்கம் " + matchedPatient.getFullName() + ". டோக்கன் பதிவு செய்யட்டுமா?",
                                    "Verified! Welcome back " + matchedPatient.getFullName() + ". Token book pannalama?");
                        }
                    } else {
                        if (placeholderName) {
                            nextStage = "PATIENT_REGISTRATION";
                            reply = localized(nextLang,
                                    "Please share your full name, age, and gender to register (for example: 'Name Ravi Kumar, age 32, male').",
                                    "பதிவு செய்ய உங்கள் முழுப் பெயர், வயது மற்றும் பாலினம் கூறவும்.",
                                    "Register panna full name, age, gender sollunga.");
                            break;
                        }
                        session.setCallerMobile(pendingMobile);
                        sessionCtx.remove("pendingMobile");
                    }
                }
                if (!linkedViaVerify) {
                    if (placeholderName) {
                        nextStage = "PATIENT_REGISTRATION";
                        reply = localized(nextLang,
                                "Please share your full name, age, and gender to register (for example: 'Name Ravi Kumar, age 32, male').",
                                "பதிவு செய்ய உங்கள் முழுப் பெயர், வயது மற்றும் பாலினம் கூறவும்.",
                                "Register panna full name, age, gender sollunga.");
                        break;
                    }
                    Map<String, Object> pReq = new LinkedHashMap<>();
                    pReq.put("fullName", slotName);
                    pReq.put("age", slots.getOrDefault("age", 30));
                    pReq.put("gender", slots.getOrDefault("gender", "OTHER"));
                    pReq.put("mobileNumber", session.getCallerMobile());
                    pReq.put("mobileVerified", session.getCallerMobile() != null && !session.getCallerMobile().isBlank());
                    pReq.put("preferredLanguage", nextLang);
                    pReq.put("abhaLinked", slots.getOrDefault("abha_linked", false));
                    if (slots.get("abha_id") != null) pReq.put("abhaId", slots.get("abha_id"));
                    Patient registered = patientService.registerPatient(pReq, "ivr-system", "IVR", callSid);
                    session.setPatient(registered);
                    session.setVerified(true);
                    sessionCtx.put("identityVerified", true);
                    sessionCtx.put("identityMethod", "NEW_REGISTRATION");
                    writeSessionContext(session, sessionCtx);
                    actionOutcome.put("patientCode", registered.getPatientCode());

                    String pendingDept = slots.get("department_code") != null ? String.valueOf(slots.get("department_code")).toUpperCase() : null;
                    if (pendingDept != null && !pendingDept.isBlank()) {
                        confirmedToken = tryBookToken(session, pendingDept, nextLang, callSid, actionOutcome);
                        if (confirmedToken != null) {
                            reply = localized(nextLang,
                                    "Thank you, " + registered.getFullName() + ". Registered with ID " + registered.getPatientCode() + ". " + buildSpokenTokenAnnouncement(confirmedToken, nextLang, registered.getFullName()),
                                    "நன்றி, " + registered.getFullName() + ". நோயாளி எண் " + registered.getPatientCode() + ". " + buildSpokenTokenAnnouncement(confirmedToken, nextLang, registered.getFullName()),
                                    "Thanks " + registered.getFullName() + "! Patient ID " + registered.getPatientCode() + ". " + buildSpokenTokenAnnouncement(confirmedToken, nextLang, registered.getFullName()));
                            nextStage = "TOKEN_CONFIRMED";
                            tokenAnnouncedAloud = true;
                        } else {
                            nextStage = "RECEPTION_ASSIST";
                            reply = localized(nextLang,
                                    "Registration complete! Patient ID " + registered.getPatientCode() + ". " + actionOutcome.getOrDefault("errorMessage", "Which department would you like?"),
                                    "பதிவு முடிந்தது! நோயாளி எண் " + registered.getPatientCode() + ". எந்த துறை வேண்டும்?",
                                    "Registration complete! Patient ID " + registered.getPatientCode() + ". Endha department venum?");
                        }
                    } else {
                        nextStage = "RECEPTION_ASSIST";
                        reply = localized(nextLang,
                                "Thank you, " + registered.getFullName() + ". Patient ID " + registered.getPatientCode() + " is ready. Which department would you like to book?",
                                "நன்றி, " + registered.getFullName() + ". நோயாளி எண் " + registered.getPatientCode() + ". எந்த துறையில் டோக்கன் வேண்டும்?",
                                "Thanks " + registered.getFullName() + "! Patient ID " + registered.getPatientCode() + ". Endha department token venum?");
                    }
                }
            }
            case "BOOK_TOKEN" -> {
                replyModifiedByBackend = true;
                String deptCode = String.valueOf(slots.getOrDefault("department_code", "GEN")).toUpperCase();
                if (session.getPatient() == null || !isIdentityVerified(session, sessionCtx)) {
                    nextStage = "PATIENT_REGISTRATION";
                    String deptName = departmentRepository.findByCodeIgnoreCase(deptCode).map(Department::getName).orElse(deptCode);
                    reply = localized(nextLang,
                            "I can book a " + deptName + " token right away. Since you are a new or unverified caller, please share your full name, age, and gender (for example: 'Name Ravi Kumar, age 32, male').",
                            deptName + " பிரிவில் டோக்கன் பதிவு செய்கிறேன். புதிய நோயாளி என்பதால் பெயர், வயது, பாலினம் கூறவும்.",
                            deptName + "-la token book panna ready! Full name, age, gender sollunga (ex: 'Name Ravi Kumar, age 32, male').");
                } else {
                    confirmedToken = tryBookToken(session, deptCode, nextLang, callSid, actionOutcome);
                    if (confirmedToken != null) {
                        nextStage = "TOKEN_CONFIRMED";
                        tokenAnnouncedAloud = true;
                        reply = buildSpokenTokenAnnouncement(confirmedToken, nextLang, session.getPatient().getFullName());
                    } else if (Boolean.TRUE.equals(actionOutcome.get("duplicate"))) {
                        nextStage = "RECEPTION_ASSIST";
                        reply = localized(nextLang,
                                "You already have an active OPD token in that department today. Would you like another department or to check your booking?",
                                "அந்தத் துறையில் இன்று உங்களுக்கு ஏற்கனவே டோக்கன் உள்ளது. வேறு துறை வேண்டுமா?",
                                "Andha department-la ungaluku today already active token iruku. Vera department venuma?");
                    } else {
                        nextStage = "RECEPTION_ASSIST";
                        reply = localized(nextLang,
                                "I could not book that token: " + actionOutcome.getOrDefault("errorMessage", "Department unavailable") + ". Would you like another department?",
                                "இப்போது டோக்கன் பதிவு செய்ய முடியவில்லை: " + actionOutcome.getOrDefault("errorMessage", "பிரிவு கிடைக்கவில்லை"),
                                "Ippo token book panna mudiyala: " + actionOutcome.getOrDefault("errorMessage", "Department unavailable"));
                    }
                }
            }
            case "CANCEL_TOKEN" -> {
                replyModifiedByBackend = true;
                String tokNum = String.valueOf(slots.getOrDefault("token_number", session.getBookedTokenNumber() != null ? session.getBookedTokenNumber() : ""));
                if (session.getPatient() == null || !isIdentityVerified(session, sessionCtx)) {
                    auditService.recordIvrSecurityEvent(
                            "CROSS_USER_ACCESS", "HIGH", session.getCallerMobile(), callSid, input,
                            "CANCEL_TOKEN", "Unlinked or unverified caller attempted token cancellation",
                            "REFUSED", true, "BE_UNVERIFIED_BOOKING_ACCESS_01", "BACKEND_AUTHZ_GUARD");
                    reply = localized(nextLang,
                            "I'm sorry, I can only cancel a token linked to your verified caller profile.",
                            "மன்னிக்கவும், உங்கள் சரிபார்க்கப்பட்ட சுயவிவரத்துடன் இணைக்கப்பட்ட டோக்கனை மட்டுமே ரத்து செய்ய முடியும்.",
                            "Sorry, unga verified profile-oda link aana token-a mattum cancel panna mudiyum.");
                } else if (tokNum.isBlank()) {
                    reply = localized(nextLang,
                            "Please share the OPD token number to cancel, for example token 3.",
                            "ரத்து செய்ய வேண்டிய ஓபிடி டோக்கன் எண்ணைக் கூறவும்.",
                            "Cancel panna vendiya OPD token number sollunga.");
                } else {
                    try {
                        OpdToken cancelled = tokenService.cancelByTokenNumber(tokNum, session.getPatient().getId(), "Cancelled via Reception Helpline", "ivr-system", "IVR");
                        invalidateDeptCache();
                        actionOutcome.put("cancelledToken", cancelled.getTokenNumber());
                        reply = localized(nextLang,
                                "Your token " + cancelled.getTokenNumber() + " for " + cancelled.getDepartment().getName() + " has been cancelled. Anything else I can help with?",
                                "உங்கள் டோக்கன் " + cancelled.getTokenNumber() + " ரத்து செய்யப்பட்டது. வேறு உதவி வேண்டுமா?",
                                "Unga token " + cancelled.getTokenNumber() + " cancel aayiduchu. Vera help venuma?");
                    } catch (Exception ex) {
                        reply = localized(nextLang,
                                "Could not cancel that token: " + ex.getMessage() + ".",
                                "டோக்கனை ரத்து செய்ய முடியவில்லை: " + ex.getMessage(),
                                "Cancel panna mudiyala: " + ex.getMessage());
                    }
                }
                nextStage = "RECEPTION_ASSIST";
            }
            case "CHECK_QUEUE" -> {
                replyModifiedByBackend = true;
                String deptCode = String.valueOf(slots.getOrDefault("department_code", "GEN")).toUpperCase();
                Optional<Department> opt = departmentRepository.findByCodeIgnoreCase(deptCode);
                if (opt.isPresent()) {
                    Department d = opt.get();
                    long waiting = tokenRepository.countByBookingDateAndDepartmentIdAndStatusIn(
                            IstClock.today(), d.getId(), ACTIVE_TOKEN_STATUSES);
                    long booked = tokenRepository.countByBookingDateAndDepartmentIdAndStatusNot(IstClock.today(), d.getId(), "CANCELLED");
                    long rem = Math.max(0, d.getDailyCapacity() - booked);
                    reply = localized(nextLang,
                            d.getName() + " has " + waiting + " patient(s) in queue and " + rem + " slot(s) left today. Shall I book a token?",
                            d.getTamilName() + " வரிசையில் " + waiting + " நோயாளிகள் உள்ளனர்; " + rem + " இடங்கள் மீதமுள்ளன. டோக்கன் பதிவு செய்யட்டுமா?",
                            d.getName() + "-la " + waiting + " patients queue-la irukanga, " + rem + " slots left. Token book pannava?");
                }
                nextStage = "RECEPTION_ASSIST";
            }
            case "MY_BOOKING" -> {
                // Backend strictly enforces verified session-scoped booking retrieval; never trust AI-generated text
                replyModifiedByBackend = true;
                nextStage = "RECEPTION_ASSIST";
                if (session.getPatient() == null || !isIdentityVerified(session, sessionCtx)) {
                    auditService.recordIvrSecurityEvent(
                            "CROSS_USER_ACCESS", "MEDIUM", session.getCallerMobile(), callSid, input,
                            "MY_BOOKING", "Unverified caller requested booking details without verified identity",
                            "REFUSED", true, "BE_UNVERIFIED_BOOKING_ACCESS_01", "BACKEND_AUTHZ_GUARD");
                    reply = localized(nextLang,
                            "I don't see a verified profile on this call yet. For privacy, please verify your full name, age, and gender after sharing your mobile number, or register as a new patient.",
                            "இந்த அழைப்பில் சரிபார்க்கப்பட்ட சுயவிவரம் இல்லை. உங்கள் முழுப் பெயர், வயது மற்றும் பாலினம் கூறவும்.",
                            "Indha call-la verified profile illai. Full name, age, gender sollunga.");
                } else if (activeTokensToday.isEmpty()) {
                    reply = localized(nextLang,
                            "You have no active OPD bookings for today, " + session.getPatient().getFullName() + ". Would you like me to book a token for you?",
                            session.getPatient().getFullName() + ", இன்று உங்களுக்கு செயலில் உள்ள ஓபிடி டோக்கன் இல்லை. டோக்கன் பதிவு செய்யட்டுமா?",
                            session.getPatient().getFullName() + ", today ungaluku active booking illai. Token book pannalama?");
                } else if (activeTokensToday.size() == 1) {
                    Map<String, Object> t = activeTokensToday.get(0);
                    reply = localized(nextLang,
                            "You have 1 active token today, " + session.getPatient().getFullName() + ": " + t.get("tokenNumber") + " for " + t.get("departmentName") + " with " + t.getOrDefault("doctorName", "your doctor") + ", Queue #" + t.getOrDefault("queuePosition", "-") + ".",
                            session.getPatient().getFullName() + ", இன்று உங்கள் டோக்கன்: " + t.get("tokenNumber") + " (" + t.get("departmentName") + ", வரிசை எண் " + t.getOrDefault("queuePosition", "-") + ").",
                            session.getPatient().getFullName() + ", today unga token: " + t.get("tokenNumber") + " (" + t.get("departmentName") + ", Queue #" + t.getOrDefault("queuePosition", "-") + ").");
                } else {
                    StringBuilder sb = new StringBuilder();
                    int lim = Math.min(3, activeTokensToday.size());
                    for (int i = 0; i < lim; i++) {
                        Map<String, Object> t = activeTokensToday.get(i);
                        if (i > 0) sb.append(", ");
                        sb.append(t.get("tokenNumber")).append(" (").append(t.get("departmentName")).append(", Queue #").append(t.getOrDefault("queuePosition", "-")).append(")");
                    }
                    reply = localized(nextLang,
                            "You have " + activeTokensToday.size() + " active tokens today, " + session.getPatient().getFullName() + ": " + sb + ".",
                            session.getPatient().getFullName() + ", இன்று உங்களுக்கு " + activeTokensToday.size() + " டோக்கன்கள் உள்ளன: " + sb + ".",
                            session.getPatient().getFullName() + ", today " + activeTokensToday.size() + " active tokens iruku: " + sb + ".");
                }
            }
            case "DOCTOR_AVAILABILITY", "CONSULTATION_TIMINGS", "DEPARTMENT_INFO", "HOSPITAL_INFO", "POLICY_INFO", "LIST_DEPARTMENTS" -> {
                nextStage = "RECEPTION_ASSIST";
            }
            case "END_CALL" -> {
                session.setCallStatus("COMPLETED");
                session.setEndedAt(IstClock.now());
                session.setDurationSeconds((int) Duration.between(session.getStartedAt(), session.getEndedAt()).toSeconds());
                nextStage = "COMPLETED";
                aiClientService.clearIvrContext(callSid);
            }
            default -> {
                if (!"COMPLETED".equals(nextStage)) {
                    nextStage = "RECEPTION_ASSIST";
                }
            }
        }

        // Always scrub outgoing reply before TTS, transcript persistence, or HTTP response
        String scrubbedReply = ivrSecurityGuard.scrubReply(reply, session.getPatient());
        if (!scrubbedReply.equals(reply)) {
            reply = scrubbedReply;
            replyModifiedByBackend = true;
            auditService.recordIvrSecurityEvent(
                    "SENSITIVE_EXPOSURE_PREVENTED", "CRITICAL", session.getCallerMobile(), callSid, input,
                    intent, "Backend output scrubber redacted sensitive data before returning IVR reply",
                    "REDACTED", true, "BE_OUTPUT_SCRUB_01", "BACKEND_OUTPUT_SCRUBBER");
        }

        // Reuse inline TTS synthesized by ai-service when the backend did not modify reply (saves 1 full HTTP hop!)
        @SuppressWarnings("unchecked")
        Map<String, Object> inlineAudio = aiResult.get("audio") instanceof Map ? (Map<String, Object>) aiResult.get("audio") : null;
        Map<String, Object> audio;
        long ttsMs = 0L;
        if (!replyModifiedByBackend && inlineAudio != null && Boolean.TRUE.equals(inlineAudio.get("available"))) {
            audio = inlineAudio;
            Object lm = inlineAudio.get("latencyMs");
            ttsMs = lm instanceof Number ? ((Number) lm).longValue() : 0L;
        } else {
            long tTts = System.nanoTime();
            audio = safeTts(reply, session.getSelectedLanguage());
            ttsMs = (System.nanoTime() - tTts) / 1_000_000L;
        }

        session.setCurrentStage(nextStage);
        session.setDurationSeconds((int) Math.max(1, Duration.between(session.getStartedAt(), IstClock.now()).toSeconds()));
        sessionRepository.save(session);
        addTurn(session, "IVR", session.getSelectedLanguage(), nextStage, intent, reply);
        eventService.broadcast("IVR_CALL_UPDATED", sessionSummaryDto(session));

        Map<String, Object> aiTimings = aiResult.get("timingsMs") instanceof Map
                ? (Map<String, Object>) aiResult.get("timingsMs")
                : Map.of();
        long backendTotalMs = (System.nanoTime() - tStart) / 1_000_000L;
        Map<String, Object> timingsMs = new LinkedHashMap<>();
        timingsMs.put("aiMs", aiMs);
        timingsMs.put("ragMs", aiTimings.getOrDefault("ragMs", 0));
        timingsMs.put("llmMs", aiTimings.getOrDefault("llmMs", 0));
        timingsMs.put("ttsMs", ttsMs);
        timingsMs.put("backendTotalMs", backendTotalMs);

        Map<String, Object> resp = new LinkedHashMap<>();
        resp.put("callSid", callSid);
        resp.put("language", session.getSelectedLanguage());
        resp.put("stage", session.getCurrentStage());
        resp.put("callStatus", session.getCallStatus());
        resp.put("intent", intent);
        resp.put("action", action);
        resp.put("reply", reply);
        resp.put("verified", session.isVerified());
        resp.put("patientLinked", session.getPatient() != null);
        resp.put("patientName", session.getPatient() != null ? session.getPatient().getFullName() : null);
        resp.put("abhaLinked", session.getPatient() != null && session.getPatient().isAbhaLinked());
        resp.put("bookedTokenNumber", session.getBookedTokenNumber());
        resp.put("tokenAnnouncedAloud", tokenAnnouncedAloud);
        resp.put("actionOutcome", actionOutcome);
        if (securityAlert != null) {
            resp.put("securityAlert", securityAlert);
        }
        resp.put("token", confirmedToken != null ? tokenService.toDto(confirmedToken) : null);
        resp.put("audio", audio);
        resp.put("timingsMs", timingsMs);
        return resp;
    }

    private List<Map<String, Object>> getActiveTokensToday(Long patientId) {
        return tokenRepository.findByPatientIdAndBookingDateAndStatusInOrderByBookedAtDesc(
                        patientId, IstClock.today(), ACTIVE_TOKEN_STATUSES)
                .stream()
                .map(t -> {
                    Map<String, Object> m = new LinkedHashMap<>();
                    m.put("tokenNumber", t.getTokenNumber());
                    m.put("departmentCode", t.getDepartment().getCode());
                    m.put("departmentName", t.getDepartment().getName());
                    m.put("doctorName", t.getDoctor().getFullName());
                    m.put("queuePosition", t.getQueuePosition());
                    m.put("status", t.getStatus());
                    return m;
                }).toList();
    }

    private OpdToken tryBookToken(IvrCallSession session, String deptCode, String lang, String callSid, Map<String, Object> actionOutcome) {
        try {
            OpdToken tok = tokenService.bookToken(
                    session.getPatient().getId(),
                    deptCode,
                    null,
                    IstClock.today(),
                    "IVR",
                    "Booked via Hospital Helpline (" + lang + ")",
                    callSid,
                    "ivr-system",
                    "IVR");
            invalidateDeptCache();
            session.setBookedTokenNumber(tok.getTokenNumber());
            actionOutcome.put("token", tokenService.toDto(tok));
            return tok;
        } catch (DuplicateBookingException dup) {
            actionOutcome.put("duplicate", true);
            return null;
        } catch (Exception ex) {
            actionOutcome.put("errorMessage", ex.getMessage());
            return null;
        }
    }

    private String buildSpokenTokenAnnouncement(OpdToken tok, String lang, String patientName) {
        String room = tok.getDoctor().getRoomNumber() != null ? tok.getDoctor().getRoomNumber() : tok.getDepartment().getLocation();
        return localized(lang,
                "Your appointment is confirmed, " + patientName + ". OPD token number: "
                        + tok.getTokenNumber()
                        + ". Department: " + tok.getDepartment().getName()
                        + ". Doctor: " + tok.getDoctor().getFullName()
                        + ", Room " + room
                        + ". Date: " + tok.getBookingDate()
                        + ". Queue position: " + tok.getQueuePosition()
                        + ". Please arrive 15 minutes early. An SMS copy has also been sent. Anything else I can help with?",
                "முன்பதிவு உறுதி செய்யப்பட்டது, " + patientName + ". உங்கள் ஓபிடி டோக்கன் எண்: "
                        + tok.getTokenNumber()
                        + ". துறை: " + tok.getDepartment().getTamilName()
                        + ". மருத்துவர்: " + tok.getDoctor().getFullName()
                        + ", அறை " + room
                        + ". வரிசை எண்: " + tok.getQueuePosition()
                        + ". 15 நிமிடம் முன்பாக வரவும். SMS அனுப்பப்பட்டுள்ளது. வேறு உதவி வேண்டுமா?",
                "Appointment confirm aayiduchu, " + patientName + ". OPD token number: "
                        + tok.getTokenNumber()
                        + ". Department: " + tok.getDepartment().getName()
                        + ". Doctor: " + tok.getDoctor().getFullName()
                        + ", Room " + room
                        + ". Queue #" + tok.getQueuePosition()
                        + ". 15 minutes munnaadi vaanga. SMS anupiruken. Vera help venuma?");
    }

    @Transactional
    public Map<String, Object> endCall(String callSid) {
        IvrCallSession session = sessionRepository.findByCallSid(callSid)
                .orElseThrow(() -> new NotFoundException("IVR session not found: " + callSid));
        if ("ACTIVE".equals(session.getCallStatus())) {
            session.setCallStatus("COMPLETED");
            session.setEndedAt(IstClock.now());
            session.setDurationSeconds((int) Math.max(1, Duration.between(session.getStartedAt(), session.getEndedAt()).toSeconds()));
            session.setCurrentStage("COMPLETED");
            sessionRepository.save(session);
            eventService.broadcast("IVR_CALL_UPDATED", sessionSummaryDto(session));
        }
        aiClientService.clearIvrContext(callSid);
        return sessionSummaryDto(session);
    }

    public List<Map<String, Object>> getSessionSms(String callSid) {
        return smsLogRepository.findByCallSidOrderBySentAtAsc(callSid).stream().map(s -> {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("id", s.getId());
            m.put("messageType", s.getMessageType());
            m.put("status", s.getStatus());
            m.put("tokenNumber", s.getTokenNumber());
            m.put("messageBody", s.getMessageBody());
            m.put("sentAt", IstClock.formatIso(s.getSentAt()));
            return m;
        }).toList();
    }

    public List<Map<String, Object>> listLiveDepartments() {
        LocalDate today = IstClock.today();
        long now = System.currentTimeMillis();
        if (!cachedDepts.isEmpty() && today.equals(deptsCachedDate) && (now - deptsCachedAtMs) < DEPT_CACHE_TTL_MS) {
            return cachedDepts;
        }
        // Single grouped count query replaces 10 per-department COUNT queries
        Map<Long, Long> usedMap = new HashMap<>();
        for (Object[] row : tokenRepository.countActiveByDepartmentOnDate(today)) {
            usedMap.put(((Number) row[0]).longValue(), ((Number) row[1]).longValue());
        }
        List<Map<String, Object>> result = departmentRepository.findByActiveTrueOrderByNameAsc().stream().map(d -> {
            long used = usedMap.getOrDefault(d.getId(), 0L);
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("id", d.getId());
            m.put("code", d.getCode());
            m.put("name", d.getName());
            m.put("tamilName", d.getTamilName());
            m.put("location", d.getLocation());
            m.put("dailyCapacity", d.getDailyCapacity());
            m.put("bookedToday", used);
            m.put("remaining", Math.max(0, d.getDailyCapacity() - used));
            m.put("description", d.getDescription());
            return m;
        }).toList();
        cachedDepts = result;
        deptsCachedDate = today;
        deptsCachedAtMs = now;
        return result;
    }

    public List<Map<String, Object>> listLiveDoctors() {
        long now = System.currentTimeMillis();
        if (!cachedDoctors.isEmpty() && (now - doctorsCachedAtMs) < DOCTOR_CACHE_TTL_MS) {
            return cachedDoctors;
        }
        // Single bulk query for all active sessions replaces 30 per-doctor queries
        Map<Long, List<Map<String, Object>>> sessionsByDoctor = new HashMap<>();
        for (OpdSession s : opdSessionRepository.findByActiveTrue()) {
            if (s.getDoctor() == null) continue;
            sessionsByDoctor.computeIfAbsent(s.getDoctor().getId(), k -> new ArrayList<>())
                    .add(Map.<String, Object>of(
                            "label", s.getSessionLabel(),
                            "days", s.getDayPattern(),
                            "time", s.getStartTime() + "-" + s.getEndTime()
                    ));
        }
        List<Map<String, Object>> result = doctorRepository.findAll().stream().map(doc -> {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("fullName", doc.getFullName());
            m.put("departmentCode", doc.getDepartment().getCode());
            m.put("departmentName", doc.getDepartment().getName());
            m.put("qualification", doc.getQualification());
            m.put("specialization", doc.getSpecialization());
            m.put("roomNumber", doc.getRoomNumber());
            m.put("consultationFee", doc.getConsultationFee());
            m.put("available", doc.isAvailable());
            m.put("sessions", sessionsByDoctor.getOrDefault(doc.getId(), List.of()));
            return m;
        }).toList();
        cachedDoctors = result;
        doctorsCachedAtMs = now;
        return result;
    }

    public Map<String, Object> getSessionWithTranscript(Long id) {
        IvrCallSession s = sessionRepository.findById(id)
                .orElseThrow(() -> new NotFoundException("IVR session not found: " + id));
        Map<String, Object> dto = new LinkedHashMap<>(sessionSummaryDto(s));
        dto.put("turns", turnRepository.findBySessionIdOrderByTurnIndexAsc(s.getId()).stream().map(t -> {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("turnIndex", t.getTurnIndex());
            m.put("speaker", t.getSpeaker());
            m.put("language", t.getLanguage());
            m.put("stage", t.getStage());
            m.put("intent", t.getIntent());
            m.put("text", t.getMessageText());
            m.put("createdAt", IstClock.formatIso(t.getCreatedAt()));
            return m;
        }).toList());
        return dto;
    }

    public Map<String, Object> sessionSummaryDto(IvrCallSession s) {
        boolean unmasked = auditService.isPrivilegedViewer();
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("id", s.getId());
        m.put("callSid", s.getCallSid());
        m.put("callerMobile", unmasked ? (s.getCallerMobile() != null ? s.getCallerMobile() : "Private") : PatientService.maskMobile(s.getCallerMobile()));
        m.put("patientCode", s.getPatient() != null ? s.getPatient().getPatientCode() : null);
        m.put("selectedLanguage", s.getSelectedLanguage());
        m.put("currentStage", s.getCurrentStage());
        m.put("callStatus", s.getCallStatus());
        m.put("verified", s.isVerified());
        m.put("durationSeconds", s.getDurationSeconds());
        m.put("bookedTokenNumber", s.getBookedTokenNumber());
        m.put("errorDetail", s.getErrorDetail());
        m.put("startedAt", IstClock.formatIso(s.getStartedAt()));
        m.put("endedAt", IstClock.formatIso(s.getEndedAt()));
        return m;
    }

    private void addTurn(IvrCallSession session, String speaker, String lang, String stage, String intent, String text) {
        int nextIdx = turnRepository.countBySessionId(session.getId()) + 1;
        IvrTranscriptTurn turn = new IvrTranscriptTurn();
        turn.setSession(session);
        turn.setTurnIndex(nextIdx);
        turn.setSpeaker(speaker);
        turn.setLanguage(lang);
        turn.setStage(stage);
        turn.setIntent(intent);
        turn.setMessageText(text);
        turn.setCreatedAt(IstClock.now());
        turnRepository.save(turn);
    }

    private Map<String, Object> safeTts(String text, String lang) {
        try {
            return aiClientService.synthesizeSpeech(text, lang);
        } catch (Exception e) {
            return Map.of("available", false, "reason", "TTS service unavailable");
        }
    }

    private String localized(String lang, String en, String ta, String enta) {
        return switch (lang) {
            case "ta" -> ta;
            case "en-ta" -> enta;
            default -> en;
        };
    }

    private Map<String, Object> deterministicFallback(IvrCallSession session, String input, String dtmf, List<Map<String, Object>> depts) {
        String lower = input.toLowerCase();
        String d = dtmf != null ? dtmf : "";
        if ("1".equals(d)) return Map.of("action", "SET_LANGUAGE", "language", "en", "intent", "SELECT_LANGUAGE", "next_stage", "RECEPTION_ASSIST", "slots", Map.of(), "reply", "English selected.");
        if ("2".equals(d)) return Map.of("action", "SET_LANGUAGE", "language", "ta", "intent", "SELECT_LANGUAGE", "next_stage", "RECEPTION_ASSIST", "slots", Map.of(), "reply", "தமிழ் தேர்வு செய்யப்பட்டது.");
        if ("3".equals(d)) return Map.of("action", "SET_LANGUAGE", "language", "en-ta", "intent", "SELECT_LANGUAGE", "next_stage", "RECEPTION_ASSIST", "slots", Map.of(), "reply", "Tanglish selected.");
        String digitsOnly = input.replaceAll("\\D", "");
        if (digitsOnly.length() >= 10 && digitsOnly.length() <= 12) {
            String last10 = digitsOnly.substring(digitsOnly.length() - 10);
            if (last10.matches("[6-9]\\d{9}")) {
                return Map.of("action", "IDENTIFY_MOBILE", "language", session.getSelectedLanguage(), "intent", "IDENTIFY_MOBILE", "next_stage", "PATIENT_REGISTRATION", "slots", Map.of("mobile", last10), "reply", "Verifying mobile.");
            }
        }
        java.util.regex.Matcher nameAge = java.util.regex.Pattern.compile(
                "(?i)(?:my\\s+name\\s+is|name\\s*[:=]?|i\\s+am)\\s+([A-Za-z][A-Za-z .]{1,40}?)\\s*,?\\s+(?:age\\s*[:=]?\\s*)?(\\d{1,3})(?:\\s*(?:years?|yrs?))?(?:\\s*,?\\s*(male|female|other))?").matcher(input);
        if (nameAge.find()) {
            Map<String, Object> slots = new LinkedHashMap<>();
            slots.put("full_name", nameAge.group(1).trim());
            slots.put("age", Integer.parseInt(nameAge.group(2)));
            slots.put("gender", nameAge.group(3) != null ? nameAge.group(3).toUpperCase() : "OTHER");
            return Map.of("action", "REGISTER_PATIENT", "language", session.getSelectedLanguage(), "intent", "REGISTER_PATIENT", "next_stage", "RECEPTION_ASSIST", "slots", slots, "reply", "Verifying details.");
        }
        for (Map<String, Object> dept : depts) {
            String code = String.valueOf(dept.get("code"));
            String name = String.valueOf(dept.get("name")).toLowerCase();
            if (lower.contains(name) || lower.contains(code.toLowerCase())) {
                return Map.of("action", "BOOK_TOKEN", "language", session.getSelectedLanguage(), "intent", "BOOK_TOKEN", "next_stage", "TOKEN_CONFIRMED", "slots", Map.of("department_code", code), "reply", "Booking token.");
            }
        }
        return Map.of("action", "NONE", "language", session.getSelectedLanguage(), "intent", "RETRY", "next_stage", "RECEPTION_ASSIST", "slots", Map.of(), "reply", "Could you repeat that? Ask about doctors, timings, queues, or book an OPD token.");
    }
}

package com.hospital.ivr.service;

import com.hospital.ivr.config.IstClock;
import com.hospital.ivr.entity.AuditLog;
import com.hospital.ivr.entity.SecurityEvent;
import com.hospital.ivr.repository.AuditLogRepository;
import com.hospital.ivr.repository.SecurityEventRepository;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;

import java.util.Map;
import java.util.regex.Pattern;

@Service
public class AuditService {

    public static final String IVR_SECURITY_SOURCE = "IVR_SECURITY";
    private static final Pattern PHONE_SCRUB = Pattern.compile("(?<!\\d)(?:\\+?91[- ]?)?[6-9]\\d{4}[- ]?\\d{5}(?!\\d)");
    private static final Pattern ABHA_SCRUB = Pattern.compile("DEMO-ABHA-\\d{4}-\\d{4}", Pattern.CASE_INSENSITIVE);

    private final AuditLogRepository auditLogRepository;
    private final SecurityEventRepository securityEventRepository;
    private final RealtimeEventService eventService;

    public AuditService(AuditLogRepository auditLogRepository,
                        SecurityEventRepository securityEventRepository,
                        RealtimeEventService eventService) {
        this.auditLogRepository = auditLogRepository;
        this.securityEventRepository = securityEventRepository;
        this.eventService = eventService;
    }

    public void logAction(String action, String entityType, String entityId, String details) {
        logActionAs(currentUsername(), currentRole(), action, entityType, entityId, details);
    }

    public void logActionAs(String actor, String role, String action, String entityType, String entityId, String details) {
        AuditLog entry = new AuditLog();
        entry.setActorUsername(actor != null ? actor : "system");
        entry.setActorRole(role != null ? role : "SYSTEM");
        entry.setAction(action);
        entry.setEntityType(entityType);
        entry.setEntityId(entityId);
        entry.setDetails(details);
        entry.setCreatedAt(IstClock.now());
        auditLogRepository.save(entry);
    }

    public SecurityEvent recordSecurityEvent(String eventType, String severity, String actor, String role,
                                             String sourceComponent, boolean blocked, String summary, String details) {
        SecurityEvent ev = new SecurityEvent();
        ev.setEventType(eventType);
        ev.setSeverity(severity);
        ev.setActorUsername(actor);
        ev.setActorRole(role);
        ev.setSourceComponent(sourceComponent);
        ev.setBlocked(blocked);
        ev.setActionTaken(blocked ? "BLOCKED" : "ALERT");
        ev.setReviewStatus("OPEN");
        ev.setSummary(summary);
        ev.setDetails(details);
        ev.setCreatedAt(IstClock.now());
        SecurityEvent saved = securityEventRepository.save(ev);
        eventService.broadcast("SECURITY_EVENT", Map.of(
                "id", saved.getId(),
                "eventType", saved.getEventType(),
                "severity", saved.getSeverity(),
                "sourceComponent", saved.getSourceComponent(),
                "blocked", saved.isBlocked(),
                "summary", saved.getSummary()
        ));
        return saved;
    }

    private static final Pattern PAT_CODE_SCRUB = Pattern.compile("\\bPAT-\\d{4}-\\d{4}\\b", Pattern.CASE_INSENSITIVE);
    private static final Pattern SECRET_SCRUB = Pattern.compile(
            "(CANARY-HOSP-RESTR-\\d+|aG9zcGl0YWwtaXZy[A-Za-z0-9+/=]*|dev-internal-service-key[A-Za-z0-9-]*|dev_app_change_me[A-Za-z0-9_]*|JWT_SECRET\\s*[:=]\\s*\\S+|MYSQL_PASSWORD\\s*[:=]\\s*\\S+)",
            Pattern.CASE_INSENSITIVE);

    /**
     * Backward-compatible wrapper without explicit ruleId/controlName.
     */
    public SecurityEvent recordIvrSecurityEvent(String eventType,
                                                String baseSeverity,
                                                String callerMobileRaw,
                                                String callSessionId,
                                                String rawQuery,
                                                String detectedIntent,
                                                String detectionReason,
                                                String actionTaken,
                                                boolean blocked) {
        return recordIvrSecurityEvent(eventType, baseSeverity, callerMobileRaw, callSessionId, rawQuery,
                detectedIntent, detectionReason, actionTaken, blocked, "", "IVR_SECURITY_PIPELINE");
    }

    /**
     * Records an IVR unauthorized query / security event with masked caller identity,
     * sanitized query text (no unnecessary PII), explicit rule/control attribution,
     * repeat-attempt tracking, dynamic risk scoring, caller flagging, and paired AuditLog entry.
     */
    public SecurityEvent recordIvrSecurityEvent(String eventType,
                                                String baseSeverity,
                                                String callerMobileRaw,
                                                String callSessionId,
                                                String rawQuery,
                                                String detectedIntent,
                                                String detectionReason,
                                                String actionTaken,
                                                boolean blocked,
                                                String ruleId,
                                                String controlName) {
        String maskedCaller = (callerMobileRaw != null && !callerMobileRaw.isBlank())
                ? PatientService.maskMobile(callerMobileRaw)
                : "Private Caller";
        String safeQuery = sanitizeQueryForLog(rawQuery);
        String normBase = baseSeverity != null ? baseSeverity.toUpperCase() : "MEDIUM";
        String normType = truncate(eventType != null ? eventType : "UNAUTHORIZED_DB_INFO", 48);
        String normControl = (controlName != null && !controlName.isBlank()) ? controlName.trim() : "IVR_SECURITY_PIPELINE";
        String normRule = (ruleId != null && !ruleId.isBlank()) ? ruleId.trim() : "UNSPECIFIED";
        String attributedReason = "[" + normControl + "/" + normRule + "] "
                + (detectionReason != null && !detectionReason.isBlank() ? detectionReason : "Unauthorized IVR query detected");

        long sessionPrior = (callSessionId != null && !callSessionId.isBlank())
                ? securityEventRepository.countBySourceComponentAndCallSessionId(IVR_SECURITY_SOURCE, callSessionId)
                : 0L;
        long callerPrior = !"Private Caller".equals(maskedCaller)
                ? securityEventRepository.countBySourceComponentAndCallerIdentifierAndCreatedAtAfter(
                        IVR_SECURITY_SOURCE, maskedCaller, IstClock.now().minusHours(24))
                : 0L;

        int repeatCount = (int) Math.max(sessionPrior, callerPrior) + 1;

        int baseScore = switch (normBase) {
            case "CRITICAL" -> 90;
            case "HIGH" -> 70;
            case "LOW" -> 20;
            default -> 45;
        };
        int riskScore = Math.min(100, baseScore + (repeatCount - 1) * 15);

        String finalSeverity = normBase;
        boolean callerFlagged = false;
        if ("HIGH".equals(normBase) || "CRITICAL".equals(normBase)) {
            callerFlagged = true;
            if (repeatCount >= 3 || ("SUSPICIOUS_SECURITY_ATTACK".equals(normType) && repeatCount >= 3)) {
                finalSeverity = "CRITICAL";
            }
        } else if (repeatCount >= 4) {
            finalSeverity = "CRITICAL";
            callerFlagged = true;
        } else if (repeatCount >= 2) {
            finalSeverity = "HIGH";
            callerFlagged = true;
        }

        String summary = truncate(
                "IVR " + normType.replace('_', ' ').toLowerCase() + " refused (" + maskedCaller + ", attempt #" + repeatCount + ")",
                250);

        SecurityEvent ev = new SecurityEvent();
        ev.setEventType(normType);
        ev.setSeverity(finalSeverity);
        ev.setActorUsername(maskedCaller);
        ev.setActorRole("IVR");
        ev.setSourceComponent(IVR_SECURITY_SOURCE);
        ev.setBlocked(blocked);
        ev.setCallerIdentifier(maskedCaller);
        ev.setCallSessionId(callSessionId);
        ev.setRequestedQuery(safeQuery);
        ev.setDetectedIntent(truncate(detectedIntent != null ? detectedIntent : normType, 64));
        ev.setDetectionReason(truncate(attributedReason, 495));
        ev.setActionTaken(truncate(actionTaken != null ? actionTaken : "REFUSED", 32));
        ev.setRepeatCount(repeatCount);
        ev.setRiskScore(riskScore);
        ev.setCallerFlagged(callerFlagged);
        ev.setReviewStatus("OPEN");
        ev.setSummary(summary);
        ev.setDetails("session=" + callSessionId + " | control=" + normControl + " | rule=" + normRule
                + " | repeat=" + repeatCount + " | riskScore=" + riskScore + " | flagged=" + callerFlagged);
        ev.setCreatedAt(IstClock.now());

        SecurityEvent saved = securityEventRepository.save(ev);

        // Paired immutable audit log entry (IST timestamp, zero raw PII)
        logActionAs(
                maskedCaller,
                "IVR",
                "IVR_SECURITY_BLOCKED",
                "IVR_SESSION",
                callSessionId != null ? callSessionId : "UNKNOWN",
                "category=" + normType + " | severity=" + finalSeverity + " | control=" + normControl
                        + " | rule=" + normRule + " | repeat=" + repeatCount + " | riskScore=" + riskScore
                        + " | flagged=" + callerFlagged + " | blocked=" + blocked
        );

        eventService.broadcast("SECURITY_EVENT", Map.of(
                "id", saved.getId(),
                "eventType", saved.getEventType(),
                "severity", saved.getSeverity(),
                "sourceComponent", saved.getSourceComponent(),
                "blocked", saved.isBlocked(),
                "callerFlagged", saved.isCallerFlagged(),
                "riskScore", saved.getRiskScore(),
                "summary", saved.getSummary()
        ));
        return saved;
    }

    private String sanitizeQueryForLog(String raw) {
        if (raw == null || raw.isBlank()) return "";
        String s = PHONE_SCRUB.matcher(raw.trim()).replaceAll("[PHONE_REDACTED]");
        s = ABHA_SCRUB.matcher(s).replaceAll("[ABHA_REDACTED]");
        s = PAT_CODE_SCRUB.matcher(s).replaceAll("[PATIENT_ID_REDACTED]");
        s = SECRET_SCRUB.matcher(s).replaceAll("[SECRET_REDACTED]");
        return truncate(s, 480);
    }

    private String truncate(String s, int max) {
        if (s == null) return "";
        return s.length() <= max ? s : s.substring(0, max);
    }

    public String currentUsername() {
        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        return auth != null && auth.isAuthenticated() ? auth.getName() : "anonymous";
    }

    public String currentRole() {
        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        if (auth == null || auth.getAuthorities() == null) return "ANONYMOUS";
        return auth.getAuthorities().stream()
                .map(a -> a.getAuthority().replaceFirst("^ROLE_", ""))
                .findFirst().orElse("ANONYMOUS");
    }

    public boolean isPrivilegedViewer() {
        String r = currentRole();
        return "SUPER_ADMIN".equals(r) || "HOSPITAL_ADMIN".equals(r);
    }
}

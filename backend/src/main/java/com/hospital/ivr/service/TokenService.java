package com.hospital.ivr.service;

import com.hospital.ivr.config.IstClock;
import com.hospital.ivr.entity.*;
import com.hospital.ivr.exception.DuplicateBookingException;
import com.hospital.ivr.exception.NotFoundException;
import com.hospital.ivr.repository.*;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.Pageable;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDate;
import java.util.*;

@Service
public class TokenService {

    private static final List<String> ACTIVE_STATUSES = List.of("BOOKED", "CHECKED_IN", "IN_CONSULTATION");

    private final OpdTokenRepository tokenRepository;
    private final DepartmentRepository departmentRepository;
    private final DoctorRepository doctorRepository;
    private final PatientRepository patientRepository;
    private final OpdSessionRepository sessionRepository;
    private final DailyTokenSequenceRepository dailyTokenSequenceRepository;
    private final DailyTokenSequenceService dailyTokenSequenceService;
    private final SmsService smsService;
    private final AuditService auditService;
    private final RealtimeEventService eventService;

    public TokenService(OpdTokenRepository tokenRepository,
                        DepartmentRepository departmentRepository,
                        DoctorRepository doctorRepository,
                        PatientRepository patientRepository,
                        OpdSessionRepository sessionRepository,
                        DailyTokenSequenceRepository dailyTokenSequenceRepository,
                        DailyTokenSequenceService dailyTokenSequenceService,
                        SmsService smsService,
                        AuditService auditService,
                        RealtimeEventService eventService) {
        this.tokenRepository = tokenRepository;
        this.departmentRepository = departmentRepository;
        this.doctorRepository = doctorRepository;
        this.patientRepository = patientRepository;
        this.sessionRepository = sessionRepository;
        this.dailyTokenSequenceRepository = dailyTokenSequenceRepository;
        this.dailyTokenSequenceService = dailyTokenSequenceService;
        this.smsService = smsService;
        this.auditService = auditService;
        this.eventService = eventService;
    }

    public Page<Map<String, Object>> search(String search, String deptCode, String status, LocalDate date, Pageable pageable) {
        return tokenRepository.searchTokens(search, deptCode, status, date, pageable).map(this::toDto);
    }

    @Transactional(noRollbackFor = {DuplicateBookingException.class, IllegalArgumentException.class, IllegalStateException.class, NotFoundException.class})
    public OpdToken bookToken(Long patientId, String departmentCode, Long doctorId, LocalDate bookingDate,
                              String source, String notes, String callSid, String actor, String role) {
        LocalDate targetDate = bookingDate != null ? bookingDate : IstClock.today();
        Patient patient = patientRepository.findById(patientId)
                .orElseThrow(() -> new NotFoundException("Patient not found: " + patientId));

        Department deptRef = departmentRepository.findByCodeIgnoreCase(departmentCode)
                .orElseThrow(() -> new NotFoundException("Department not found: " + departmentCode));

        // Lock 1: Daily IST sequence row (ensures unique 1, 2, 3... across all departments simultaneously)
        dailyTokenSequenceService.ensureDateRowExists(targetDate);
        DailyTokenSequence seq = dailyTokenSequenceRepository.findByBookingDateForUpdate(targetDate)
                .orElseThrow(() -> new IllegalStateException("Failed to lock daily token sequence for " + targetDate));

        // Lock 2: Department row (consistent lock ordering avoids deadlocks while checking capacity & queue)
        Department dept = departmentRepository.findByIdForUpdate(deptRef.getId())
                .orElseThrow(() -> new NotFoundException("Department not found: " + departmentCode));

        if (!dept.isActive()) {
            throw new IllegalStateException("Department " + dept.getName() + " is currently inactive");
        }

        // Duplicate booking protection
        boolean alreadyBooked = tokenRepository.existsByPatientIdAndDepartmentIdAndBookingDateAndStatusIn(
                patient.getId(), dept.getId(), targetDate, ACTIVE_STATUSES);
        if (alreadyBooked) {
            throw new DuplicateBookingException(
                    "Patient already has an active token in " + dept.getName() + " on " + targetDate);
        }

        // Capacity check
        long bookedCount = tokenRepository.countByBookingDateAndDepartmentIdAndStatusNot(targetDate, dept.getId(), "CANCELLED");
        if (bookedCount >= dept.getDailyCapacity()) {
            throw new IllegalStateException("Department " + dept.getName() + " has reached daily capacity (" + dept.getDailyCapacity() + ") for " + targetDate);
        }

        // Doctor resolution
        Doctor doctor;
        if (doctorId != null) {
            doctor = doctorRepository.findById(doctorId)
                    .orElseThrow(() -> new NotFoundException("Doctor not found: " + doctorId));
            if (!doctor.getDepartment().getId().equals(dept.getId())) {
                throw new IllegalArgumentException("Doctor does not belong to department " + dept.getName());
            }
            if (!doctor.isAvailable()) {
                throw new IllegalStateException(doctor.getFullName() + " is currently unavailable");
            }
        } else {
            List<Doctor> availableDocs = doctorRepository.findByDepartmentIdAndAvailableTrue(dept.getId());
            if (availableDocs.isEmpty()) {
                throw new IllegalStateException("No doctors currently available in " + dept.getName());
            }
            doctor = availableDocs.get((int) (bookedCount % availableDocs.size()));
        }

        OpdSession session = sessionRepository.findByDoctorIdAndActiveTrue(doctor.getId()).stream().findFirst().orElse(null);

        int queuePosition = tokenRepository.findMaxQueuePosition(targetDate, dept.getId()) + 1;
        int nextTokenNum = seq.getLastNumber() + 1;
        String tokenNumber = String.valueOf(nextTokenNum);
        while (tokenRepository.existsByBookingDateAndTokenNumber(targetDate, tokenNumber)) {
            nextTokenNum++;
            tokenNumber = String.valueOf(nextTokenNum);
        }
        seq.setLastNumber(nextTokenNum);
        seq.setUpdatedAt(IstClock.now());
        dailyTokenSequenceRepository.save(seq);

        OpdToken token = new OpdToken();
        token.setTokenNumber(tokenNumber);
        token.setPatient(patient);
        token.setDepartment(dept);
        token.setDoctor(doctor);
        token.setSession(session);
        token.setBookingDate(targetDate);
        token.setQueuePosition(queuePosition);
        token.setStatus("BOOKED");
        token.setBookingSource(source != null ? source : "ADMIN");
        token.setNotes(notes);
        token.setBookedAt(IstClock.now());
        token.setUpdatedAt(IstClock.now());

        OpdToken saved = tokenRepository.save(token);
        smsService.sendTokenConfirmation(saved, callSid);
        auditService.logActionAs(actor, role, "TOKEN_BOOKED", "OPD_TOKEN", saved.getTokenNumber(),
                "Booked token #" + saved.getTokenNumber() + " for " + patient.getPatientCode() + " in " + dept.getCode() + " via " + saved.getBookingSource());
        eventService.broadcast("TOKEN_BOOKED", toDto(saved));
        return saved;
    }

    @Transactional
    public OpdToken cancelToken(Long tokenId, String reason, String actor, String role) {
        OpdToken token = tokenRepository.findById(tokenId)
                .orElseThrow(() -> new NotFoundException("Token not found: " + tokenId));
        return doCancel(token, reason, actor, role);
    }

    @Transactional(noRollbackFor = {IllegalArgumentException.class, NotFoundException.class})
    public OpdToken cancelByTokenNumber(String tokenNumber, Long ownerPatientId, String reason, String actor, String role) {
        String cleaned = tokenNumber == null ? "" : tokenNumber.trim()
                .replaceFirst("(?i)^token\\s*(?:number|no\\.?)?\\s*#?\\s*", "")
                .replaceFirst("^#+", "")
                .trim()
                .toUpperCase();
        OpdToken token = tokenRepository.findByBookingDateAndTokenNumber(IstClock.today(), cleaned)
                .or(() -> tokenRepository.findFirstByTokenNumberOrderByBookedAtDesc(cleaned))
                .orElseThrow(() -> new NotFoundException("Token not found: " + tokenNumber));
        boolean privilegedStaff = role != null && Set.of("SUPER_ADMIN", "HOSPITAL_ADMIN", "RECEPTIONIST", "ADMIN").contains(role.toUpperCase());
        boolean missingOwner = !privilegedStaff && ownerPatientId == null;
        boolean ownerMismatch = ownerPatientId != null && !token.getPatient().getId().equals(ownerPatientId);
        if (missingOwner || ownerMismatch) {
            String reasonMsg = missingOwner
                    ? "Blocked unlinked/anonymous cancellation attempt for token " + cleaned
                    : "Blocked attempt to cancel another patient's token " + cleaned;
            auditService.recordSecurityEvent("CROSS_USER_ACCESS", "HIGH", actor, role, "TOKEN_SERVICE", true,
                    reasonMsg,
                    "control=BACKEND_AUTHZ_GUARD | rule=TOKEN_CANCEL_OWNER_CHECK | ownerPatientId=" + (ownerPatientId != null ? ownerPatientId : "null"));
            auditService.logActionAs(actor, role, "TOKEN_CANCEL_DENIED", "OPD_TOKEN", cleaned, reasonMsg);
            throw new IllegalArgumentException("You are not authorized to cancel this token");
        }
        return doCancel(token, reason, actor, role);
    }

    private OpdToken doCancel(OpdToken token, String reason, String actor, String role) {
        if ("COMPLETED".equals(token.getStatus()) || "IN_CONSULTATION".equals(token.getStatus())) {
            throw new IllegalStateException("Cannot cancel a token with status " + token.getStatus());
        }
        token.setStatus("CANCELLED");
        token.setCancellationReason(reason != null && !reason.isBlank() ? reason : "Cancelled by request");
        OpdToken saved = tokenRepository.save(token);
        smsService.sendTokenCancellation(saved);
        auditService.logActionAs(actor, role, "TOKEN_CANCELLED", "OPD_TOKEN", saved.getTokenNumber(),
                "Cancelled token " + saved.getTokenNumber() + ": " + saved.getCancellationReason());
        eventService.broadcast("TOKEN_CANCELLED", toDto(saved));
        return saved;
    }

    @Transactional
    public OpdToken updateStatus(Long tokenId, String newStatus) {
        OpdToken token = tokenRepository.findById(tokenId)
                .orElseThrow(() -> new NotFoundException("Token not found: " + tokenId));
        String upper = newStatus.toUpperCase();
        if (!List.of("BOOKED", "CHECKED_IN", "IN_CONSULTATION", "COMPLETED", "NO_SHOW").contains(upper)) {
            throw new IllegalArgumentException("Invalid token status: " + newStatus);
        }
        token.setStatus(upper);
        OpdToken saved = tokenRepository.save(token);
        auditService.logAction("TOKEN_STATUS_UPDATED", "OPD_TOKEN", saved.getTokenNumber(), "Status -> " + upper);
        eventService.broadcast("TOKEN_UPDATED", toDto(saved));
        return saved;
    }

    public Map<String, Object> toDto(OpdToken t) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("id", t.getId());
        m.put("tokenNumber", t.getTokenNumber());
        m.put("patientId", t.getPatient().getId());
        m.put("patientCode", t.getPatient().getPatientCode());
        m.put("patientName", t.getPatient().getFullName());
        m.put("patientCategory", t.getPatient().getPatientCategory());
        m.put("departmentCode", t.getDepartment().getCode());
        m.put("departmentName", t.getDepartment().getName());
        m.put("departmentLocation", t.getDepartment().getLocation());
        m.put("doctorId", t.getDoctor() != null ? t.getDoctor().getId() : null);
        m.put("doctorName", t.getDoctor() != null ? t.getDoctor().getFullName() : "Assigned at Desk");
        m.put("bookingDate", t.getBookingDate().toString());
        m.put("queuePosition", t.getQueuePosition());
        m.put("status", t.getStatus());
        m.put("bookingSource", t.getBookingSource());
        m.put("cancellationReason", t.getCancellationReason());
        m.put("notes", t.getNotes());
        m.put("bookedAt", IstClock.formatIso(t.getBookedAt()));
        return m;
    }
}

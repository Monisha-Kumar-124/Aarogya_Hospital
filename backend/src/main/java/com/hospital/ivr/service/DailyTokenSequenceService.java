package com.hospital.ivr.service;

import com.hospital.ivr.entity.DailyTokenSequence;
import com.hospital.ivr.repository.DailyTokenSequenceRepository;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDate;

/**
 * Ensures the daily sequence row exists in its own short transaction so two
 * simultaneous first-of-day bookings never abort each other on PK insert.
 */
@Service
public class DailyTokenSequenceService {

    private final DailyTokenSequenceRepository sequenceRepository;

    public DailyTokenSequenceService(DailyTokenSequenceRepository sequenceRepository) {
        this.sequenceRepository = sequenceRepository;
    }

    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void ensureDateRowExists(LocalDate bookingDate) {
        if (sequenceRepository.existsById(bookingDate)) {
            return;
        }
        try {
            sequenceRepository.saveAndFlush(new DailyTokenSequence(bookingDate, 0));
        } catch (DataIntegrityViolationException ignored) {
            // Another concurrent transaction initialized this IST date row first — safe to proceed.
        }
    }
}

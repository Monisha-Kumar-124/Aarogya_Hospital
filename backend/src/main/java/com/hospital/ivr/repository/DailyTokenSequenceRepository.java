package com.hospital.ivr.repository;

import com.hospital.ivr.entity.DailyTokenSequence;
import jakarta.persistence.LockModeType;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Lock;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;

import java.time.LocalDate;
import java.util.Optional;

public interface DailyTokenSequenceRepository extends JpaRepository<DailyTokenSequence, LocalDate> {

    @Lock(LockModeType.PESSIMISTIC_WRITE)
    @Query("SELECT s FROM DailyTokenSequence s WHERE s.bookingDate = :date")
    Optional<DailyTokenSequence> findByBookingDateForUpdate(@Param("date") LocalDate date);
}

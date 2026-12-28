package com.hospital.ivr.entity;

import com.hospital.ivr.config.IstClock;
import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.Table;

import java.time.LocalDate;
import java.time.LocalDateTime;

@Entity
@Table(name = "daily_token_sequences")
public class DailyTokenSequence {

    @Id
    @Column(name = "booking_date", nullable = false)
    private LocalDate bookingDate;

    @Column(name = "last_number", nullable = false)
    private int lastNumber = 0;

    @Column(name = "updated_at", nullable = false)
    private LocalDateTime updatedAt = IstClock.now();

    public DailyTokenSequence() {
    }

    public DailyTokenSequence(LocalDate bookingDate, int lastNumber) {
        this.bookingDate = bookingDate;
        this.lastNumber = lastNumber;
        this.updatedAt = IstClock.now();
    }

    public LocalDate getBookingDate() { return bookingDate; }
    public void setBookingDate(LocalDate bookingDate) { this.bookingDate = bookingDate; }
    public int getLastNumber() { return lastNumber; }
    public void setLastNumber(int lastNumber) { this.lastNumber = lastNumber; }
    public LocalDateTime getUpdatedAt() { return updatedAt; }
    public void setUpdatedAt(LocalDateTime updatedAt) { this.updatedAt = updatedAt; }
}

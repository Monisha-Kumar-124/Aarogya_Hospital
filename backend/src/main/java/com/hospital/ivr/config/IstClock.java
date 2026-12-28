package com.hospital.ivr.config;

import java.time.LocalDate;
import java.time.LocalDateTime;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;

/**
 * Centralized Indian Standard Time (IST — Asia/Kolkata, UTC+05:30) clock
 * so all daily resets, date queries, and timestamps are consistent regardless
 * of host OS or container default timezone.
 */
public final class IstClock {

    public static final ZoneId IST = ZoneId.of("Asia/Kolkata");
    public static final ZoneOffset IST_OFFSET = ZoneOffset.of("+05:30");

    private IstClock() {
    }

    public static LocalDate today() {
        return LocalDate.now(IST);
    }

    public static LocalDateTime now() {
        return LocalDateTime.now(IST);
    }

    public static String formatIso(LocalDateTime dateTime) {
        if (dateTime == null) {
            return null;
        }
        return dateTime.atOffset(IST_OFFSET).format(DateTimeFormatter.ISO_OFFSET_DATE_TIME);
    }
}

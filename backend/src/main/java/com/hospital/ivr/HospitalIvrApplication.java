package com.hospital.ivr;

import com.hospital.ivr.config.IstClock;
import jakarta.annotation.PostConstruct;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

import java.util.TimeZone;

@SpringBootApplication
public class HospitalIvrApplication {

    static {
        TimeZone.setDefault(TimeZone.getTimeZone(IstClock.IST));
    }

    @PostConstruct
    public void initTimezone() {
        TimeZone.setDefault(TimeZone.getTimeZone(IstClock.IST));
    }

    public static void main(String[] args) {
        TimeZone.setDefault(TimeZone.getTimeZone(IstClock.IST));
        SpringApplication.run(HospitalIvrApplication.class, args);
    }
}

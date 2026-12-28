package com.hospital.ivr.config;

import com.fasterxml.jackson.core.JsonGenerator;
import com.fasterxml.jackson.databind.JsonSerializer;
import com.fasterxml.jackson.databind.SerializerProvider;
import org.springframework.boot.autoconfigure.jackson.Jackson2ObjectMapperBuilderCustomizer;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

import java.io.IOException;
import java.time.LocalDateTime;
import java.util.TimeZone;

/**
 * Serializes all LocalDateTime values with explicit +05:30 IST offset so
 * frontends in any browser timezone render the exact Indian Standard Time instant.
 */
@Configuration
public class JacksonIstConfig {

    @Bean
    public Jackson2ObjectMapperBuilderCustomizer istJacksonCustomizer() {
        return builder -> {
            builder.timeZone(TimeZone.getTimeZone(IstClock.IST));
            builder.serializerByType(LocalDateTime.class, new JsonSerializer<LocalDateTime>() {
                @Override
                public void serialize(LocalDateTime value, JsonGenerator gen, SerializerProvider serializers) throws IOException {
                    if (value == null) {
                        gen.writeNull();
                    } else {
                        gen.writeString(IstClock.formatIso(value));
                    }
                }
            });
        };
    }
}

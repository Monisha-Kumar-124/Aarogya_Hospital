-- Simplify daily OPD token numbering (1, 2, 3...) with automatic midnight IST reset.
-- Existing historical token records remain completely unchanged.

ALTER TABLE opd_tokens
    DROP INDEX token_number,
    ADD UNIQUE KEY uq_opd_tokens_date_number (booking_date, token_number),
    ADD INDEX idx_tokens_number (token_number);

CREATE TABLE IF NOT EXISTS daily_token_sequences (
    booking_date DATE NOT NULL PRIMARY KEY,
    last_number INT NOT NULL DEFAULT 0,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

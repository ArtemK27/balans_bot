-- 002_hardening.sql: Period optimistic locking, idempotency fingerprinting, and migration-safe /a deduplication

ALTER TABLE trip_members
    ADD COLUMN periods_version INTEGER NOT NULL DEFAULT 1 CHECK (periods_version >= 1);

ALTER TABLE expenses
    ADD COLUMN idempotency_fingerprint TEXT NULL;

ALTER TABLE expenses
    ADD COLUMN source_chat_id INTEGER NULL;

UPDATE expenses
SET source_chat_id = (
    SELECT g.telegram_chat_id
    FROM trips t
    JOIN groups g ON g.id = t.group_id
    WHERE t.id = expenses.trip_id
)
WHERE source_message_id IS NOT NULL
  AND source_chat_id IS NULL;

DROP INDEX IF EXISTS idx_expenses_trip_source_msg;

CREATE UNIQUE INDEX IF NOT EXISTS idx_expenses_source_chat_msg
    ON expenses(source_chat_id, source_message_id)
    WHERE source_chat_id IS NOT NULL AND source_message_id IS NOT NULL;

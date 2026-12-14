-- 003_review_and_inactivity.sql: Needs-review flag on expenses and trip inactivity reminders

ALTER TABLE expenses
    ADD COLUMN needs_review INTEGER NOT NULL DEFAULT 0 CHECK (needs_review IN (0, 1));

CREATE INDEX IF NOT EXISTS idx_expenses_trip_needs_review
    ON expenses(trip_id)
    WHERE deleted_at IS NULL AND needs_review = 1;

ALTER TABLE trips
    ADD COLUMN inactivity_reminder_days INTEGER NOT NULL DEFAULT 5
    CHECK (inactivity_reminder_days >= 0 AND inactivity_reminder_days <= 365);

ALTER TABLE trips
    ADD COLUMN inactivity_reminded_at INTEGER NULL;

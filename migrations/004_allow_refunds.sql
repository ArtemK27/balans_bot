-- pragma: foreign_keys_off
-- 004_allow_refunds.sql: Allow non-zero signed amounts (refunds) in expenses and exact_amounts shares

CREATE TABLE expenses_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id INTEGER NOT NULL REFERENCES trips(id),
    payer_member_id INTEGER NOT NULL REFERENCES trip_members(id),
    created_by_user_id INTEGER NOT NULL,
    amount_kopecks INTEGER NOT NULL CHECK (amount_kopecks != 0),
    description TEXT NOT NULL,
    spent_at INTEGER NOT NULL,
    split_mode TEXT NOT NULL CHECK (
        split_mode IN ('by_family_auto', 'selected', 'custom_weights', 'exact_amounts')
    ),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    idempotency_key TEXT NULL,
    idempotency_fingerprint TEXT NULL,
    source_chat_id INTEGER NULL,
    source_message_id INTEGER NULL,
    needs_review INTEGER NOT NULL DEFAULT 0 CHECK (needs_review IN (0, 1)),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    deleted_at INTEGER NULL,
    deleted_by_user_id INTEGER NULL
);

INSERT INTO expenses_new (
    id,
    trip_id,
    payer_member_id,
    created_by_user_id,
    amount_kopecks,
    description,
    spent_at,
    split_mode,
    version,
    idempotency_key,
    idempotency_fingerprint,
    source_chat_id,
    source_message_id,
    needs_review,
    created_at,
    updated_at,
    deleted_at,
    deleted_by_user_id
)
SELECT
    id,
    trip_id,
    payer_member_id,
    created_by_user_id,
    amount_kopecks,
    description,
    spent_at,
    split_mode,
    version,
    idempotency_key,
    idempotency_fingerprint,
    source_chat_id,
    source_message_id,
    needs_review,
    created_at,
    updated_at,
    deleted_at,
    deleted_by_user_id
FROM expenses;

DROP TABLE expenses;
ALTER TABLE expenses_new RENAME TO expenses;

CREATE INDEX IF NOT EXISTS idx_expenses_trip_spent
    ON expenses(trip_id, spent_at)
    WHERE deleted_at IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_expenses_trip_idempotency
    ON expenses(trip_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_expenses_source_chat_msg
    ON expenses(source_chat_id, source_message_id)
    WHERE source_chat_id IS NOT NULL AND source_message_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_expenses_trip_needs_review
    ON expenses(trip_id)
    WHERE deleted_at IS NULL AND needs_review = 1;

CREATE TABLE expense_shares_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    expense_id INTEGER NOT NULL REFERENCES expenses(id) ON DELETE CASCADE,
    trip_member_id INTEGER NOT NULL REFERENCES trip_members(id),
    weight_x100 INTEGER NULL CHECK (weight_x100 IS NULL OR weight_x100 >= 0),
    amount_kopecks INTEGER NULL,
    UNIQUE(expense_id, trip_member_id)
);

INSERT INTO expense_shares_new (
    id,
    expense_id,
    trip_member_id,
    weight_x100,
    amount_kopecks
)
SELECT
    id,
    expense_id,
    trip_member_id,
    weight_x100,
    amount_kopecks
FROM expense_shares;

DROP TABLE expense_shares;
ALTER TABLE expense_shares_new RENAME TO expense_shares;

CREATE INDEX IF NOT EXISTS idx_expense_shares_expense_id
    ON expense_shares(expense_id);

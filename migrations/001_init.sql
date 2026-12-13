-- 001_init.sql: Initial schema for balans_bot v2

CREATE TABLE IF NOT EXISTS groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_chat_id INTEGER NOT NULL UNIQUE,
    title TEXT NOT NULL DEFAULT '',
    default_timezone TEXT NOT NULL DEFAULT 'UTC',
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS trips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES groups(id),
    name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'closed')),
    timezone TEXT NOT NULL DEFAULT 'UTC',
    created_by_user_id INTEGER NOT NULL,
    start_at INTEGER NOT NULL,
    end_at INTEGER NULL CHECK (end_at IS NULL OR end_at >= start_at)
);

CREATE INDEX IF NOT EXISTS idx_trips_group_id ON trips(group_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_trips_one_active_per_group
    ON trips(group_id)
    WHERE status = 'active';

CREATE TABLE IF NOT EXISTS trip_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id INTEGER NOT NULL REFERENCES trips(id),
    user_id INTEGER NOT NULL,
    display_name TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    UNIQUE(trip_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_trip_members_trip_id ON trip_members(trip_id);

CREATE TABLE IF NOT EXISTS member_periods (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_member_id INTEGER NOT NULL REFERENCES trip_members(id),
    persons_x100 INTEGER NOT NULL CHECK (persons_x100 > 0),
    start_at INTEGER NOT NULL,
    end_at INTEGER NULL CHECK (end_at IS NULL OR end_at > start_at)
);

CREATE INDEX IF NOT EXISTS idx_member_periods_member_start
    ON member_periods(trip_member_id, start_at);

CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id INTEGER NOT NULL REFERENCES trips(id),
    payer_member_id INTEGER NOT NULL REFERENCES trip_members(id),
    created_by_user_id INTEGER NOT NULL,
    amount_kopecks INTEGER NOT NULL CHECK (amount_kopecks > 0),
    description TEXT NOT NULL,
    spent_at INTEGER NOT NULL,
    split_mode TEXT NOT NULL CHECK (
        split_mode IN ('by_family_auto', 'selected', 'custom_weights', 'exact_amounts')
    ),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    idempotency_key TEXT NULL,
    source_message_id INTEGER NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    deleted_at INTEGER NULL,
    deleted_by_user_id INTEGER NULL
);

CREATE INDEX IF NOT EXISTS idx_expenses_trip_spent
    ON expenses(trip_id, spent_at)
    WHERE deleted_at IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_expenses_trip_idempotency
    ON expenses(trip_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_expenses_trip_source_msg
    ON expenses(trip_id, source_message_id)
    WHERE source_message_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS expense_shares (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    expense_id INTEGER NOT NULL REFERENCES expenses(id) ON DELETE CASCADE,
    trip_member_id INTEGER NOT NULL REFERENCES trip_members(id),
    weight_x100 INTEGER NULL CHECK (weight_x100 IS NULL OR weight_x100 >= 0),
    amount_kopecks INTEGER NULL CHECK (amount_kopecks IS NULL OR amount_kopecks >= 0),
    UNIQUE(expense_id, trip_member_id)
);

CREATE INDEX IF NOT EXISTS idx_expense_shares_expense_id
    ON expense_shares(expense_id);

CREATE TABLE IF NOT EXISTS expense_receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    expense_id INTEGER NOT NULL UNIQUE REFERENCES expenses(id) ON DELETE CASCADE,
    trip_id INTEGER NOT NULL REFERENCES trips(id),
    raw_qr TEXT NULL,
    fn TEXT NULL,
    fd TEXT NULL,
    fp TEXT NULL,
    receipt_at INTEGER NULL,
    total_kopecks INTEGER NULL CHECK (total_kopecks IS NULL OR total_kopecks > 0),
    merchant_name TEXT NULL,
    photo_file_id TEXT NULL,
    fetch_status TEXT NOT NULL DEFAULT 'none',
    raw_json TEXT NULL,
    created_at INTEGER NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_expense_receipts_trip_fiscal
    ON expense_receipts(trip_id, fn, fd, fp)
    WHERE fn IS NOT NULL;

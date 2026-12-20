"""Transactional domain repository with strict server-side financial validation."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiosqlite

from backend.calc import (
    CalculationError,
    ExpenseInput,
    ExpenseShareInput,
    MemberInfo,
    MemberPeriod,
    SplitMode,
    TripCalculation,
    allocate_expense,
    calculate_trip,
    find_orphaned_auto_expenses,
    validate_member_periods,
)
from backend.db import Database


class RepositoryError(Exception):
    """Base repository exception."""


class NotFoundError(RepositoryError):
    """Requested entity does not exist."""


class ConflictError(RepositoryError):
    """State or concurrency conflict (active trip exists, version mismatch, already joined)."""


class DomainValidationError(RepositoryError):
    """Input violates business rules or financial invariants."""


@dataclass(frozen=True, slots=True)
class Group:
    id: int
    telegram_chat_id: int
    title: str
    default_timezone: str
    created_at: int


@dataclass(frozen=True, slots=True)
class GroupSummary:
    group: Group
    active_trip_id: int | None
    active_trip_name: str | None
    latest_trip_name: str | None
    trips_count: int
    last_activity_at: int


@dataclass(frozen=True, slots=True)
class Trip:
    id: int
    group_id: int
    name: str
    status: str
    timezone: str
    created_by_user_id: int
    start_at: int
    end_at: int | None
    inactivity_reminder_days: int = 5
    inactivity_reminded_at: int | None = None


@dataclass(frozen=True, slots=True)
class TripMember:
    id: int
    trip_id: int
    user_id: int
    display_name: str
    created_at: int
    periods_version: int = 1


@dataclass(frozen=True, slots=True)
class PeriodRow:
    id: int
    trip_member_id: int
    persons_x100: int
    start_at: int
    end_at: int | None


@dataclass(frozen=True, slots=True)
class ExpenseRow:
    id: int
    trip_id: int
    payer_member_id: int
    created_by_user_id: int
    amount_kopecks: int
    description: str
    spent_at: int
    split_mode: SplitMode
    version: int
    idempotency_key: str | None
    source_message_id: int | None
    created_at: int
    updated_at: int
    deleted_at: int | None
    deleted_by_user_id: int | None
    shares: tuple[ExpenseShareInput, ...] = ()
    receipt_photo_file_id: str | None = None
    needs_review: bool = False


@dataclass(frozen=True, slots=True)
class DueInactivityReminder:
    group_id: int
    telegram_chat_id: int
    trip_id: int
    trip_name: str
    inactivity_reminder_days: int
    idle_days: int
    needs_review_count: int


@dataclass(frozen=True, slots=True)
class TripSnapshot:
    trip: Trip
    members: list[TripMember]
    periods: list[PeriodRow]
    expenses: list[ExpenseRow]  # non-deleted, ordered by spent_at ASC, id ASC


def _validate_timezone(tz_name: str) -> str:
    cleaned = tz_name.strip()
    try:
        ZoneInfo(cleaned)
    except ZoneInfoNotFoundError as exc:
        raise DomainValidationError(f"Неизвестный часовой пояс: {tz_name!r}") from exc
    return cleaned


def _row_to_group(row: aiosqlite.Row) -> Group:
    return Group(
        id=row["id"],
        telegram_chat_id=row["telegram_chat_id"],
        title=row["title"],
        default_timezone=row["default_timezone"],
        created_at=row["created_at"],
    )


def _validate_inactivity_days(days: int) -> int:
    if not isinstance(days, int) or isinstance(days, bool) or not (0 <= days <= 365):
        raise DomainValidationError(
            "Интервал напоминания о простое должен быть от 0 до 365 дней"
        )
    return days


def _row_to_trip(row: aiosqlite.Row) -> Trip:
    return Trip(
        id=row["id"],
        group_id=row["group_id"],
        name=row["name"],
        status=row["status"],
        timezone=row["timezone"],
        created_by_user_id=row["created_by_user_id"],
        start_at=row["start_at"],
        end_at=row["end_at"],
        inactivity_reminder_days=int(row["inactivity_reminder_days"]),
        inactivity_reminded_at=row["inactivity_reminded_at"],
    )


def _row_to_member(row: aiosqlite.Row) -> TripMember:
    return TripMember(
        id=row["id"],
        trip_id=row["trip_id"],
        user_id=row["user_id"],
        display_name=row["display_name"],
        created_at=row["created_at"],
        periods_version=row["periods_version"],
    )


def _compute_idempotency_fingerprint(
    *,
    created_by_user_id: int,
    payer_member_id: int,
    amount_kopecks: int,
    description: str,
    spent_at: int | None,
    split_mode: SplitMode,
    shares: tuple[ExpenseShareInput, ...],
    needs_review: bool = False,
) -> str:
    canonical: dict[str, object] = {
        "created_by_user_id": created_by_user_id,
        "payer_member_id": payer_member_id,
        "amount_kopecks": amount_kopecks,
        "description": description,
        "spent_at": spent_at,
        "split_mode": split_mode.value,
        "shares": [
            [s.member_id, s.weight_x100, s.amount_kopecks]
            for s in sorted(shares, key=lambda x: x.member_id)
        ],
    }
    if needs_review:
        canonical["needs_review"] = True
    encoded = json.dumps(canonical, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _row_to_period(row: aiosqlite.Row) -> PeriodRow:
    return PeriodRow(
        id=row["id"],
        trip_member_id=row["trip_member_id"],
        persons_x100=row["persons_x100"],
        start_at=row["start_at"],
        end_at=row["end_at"],
    )


async def _fetch_expense_row(
    conn: aiosqlite.Connection,
    expense_id: int,
) -> ExpenseRow:
    cur = await conn.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,))
    row = await cur.fetchone()
    if row is None:
        raise NotFoundError(f"Трата {expense_id} не найдена")

    cur_shares = await conn.execute(
        """
        SELECT trip_member_id, weight_x100, amount_kopecks
        FROM expense_shares
        WHERE expense_id = ?
        ORDER BY trip_member_id
        """,
        (expense_id,),
    )
    shares = tuple(
        ExpenseShareInput(
            member_id=s["trip_member_id"],
            weight_x100=s["weight_x100"],
            amount_kopecks=s["amount_kopecks"],
        )
        for s in await cur_shares.fetchall()
    )

    cur_rec = await conn.execute(
        "SELECT photo_file_id FROM expense_receipts WHERE expense_id = ?",
        (expense_id,),
    )
    rec = await cur_rec.fetchone()
    photo_file_id = rec["photo_file_id"] if rec is not None else None

    return ExpenseRow(
        id=row["id"],
        trip_id=row["trip_id"],
        payer_member_id=row["payer_member_id"],
        created_by_user_id=row["created_by_user_id"],
        amount_kopecks=row["amount_kopecks"],
        description=row["description"],
        spent_at=row["spent_at"],
        split_mode=SplitMode(row["split_mode"]),
        version=row["version"],
        idempotency_key=row["idempotency_key"],
        source_message_id=row["source_message_id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        deleted_at=row["deleted_at"],
        deleted_by_user_id=row["deleted_by_user_id"],
        shares=shares,
        receipt_photo_file_id=photo_file_id,
        needs_review=bool(row["needs_review"]),
    )


async def _require_active_trip(conn: aiosqlite.Connection, trip_id: int) -> Trip:
    cur = await conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,))
    row = await cur.fetchone()
    if row is None:
        raise NotFoundError(f"Поездка {trip_id} не найдена")
    trip = _row_to_trip(row)
    if trip.status != "active":
        raise DomainValidationError(f"Поездка «{trip.name}» уже закрыта")
    return trip


async def _load_trip_periods(
    conn: aiosqlite.Connection, trip_id: int
) -> list[MemberPeriod]:
    cur = await conn.execute(
        """
        SELECT mp.trip_member_id, mp.persons_x100, mp.start_at, mp.end_at
        FROM member_periods mp
        JOIN trip_members tm ON tm.id = mp.trip_member_id
        WHERE tm.trip_id = ?
        ORDER BY mp.trip_member_id, mp.start_at
        """,
        (trip_id,),
    )
    return [
        MemberPeriod(
            member_id=r["trip_member_id"],
            persons_x100=r["persons_x100"],
            start_at=r["start_at"],
            end_at=r["end_at"],
        )
        for r in await cur.fetchall()
    ]


async def _load_active_auto_expenses(
    conn: aiosqlite.Connection, trip_id: int
) -> list[ExpenseInput]:
    cur = await conn.execute(
        """
        SELECT id, payer_member_id, amount_kopecks, spent_at, description
        FROM expenses
        WHERE trip_id = ? AND deleted_at IS NULL AND split_mode = 'by_family_auto'
        ORDER BY spent_at, id
        """,
        (trip_id,),
    )
    return [
        ExpenseInput(
            expense_id=r["id"],
            payer_member_id=r["payer_member_id"],
            amount_kopecks=r["amount_kopecks"],
            spent_at=r["spent_at"],
            split_mode=SplitMode.BY_FAMILY_AUTO,
            description=r["description"],
        )
        for r in await cur.fetchall()
    ]


class TripRepository:
    """High-level transactional operations on groups, trips, members, periods, and expenses."""

    def __init__(
        self,
        db: Database,
        default_timezone: str = "UTC",
        default_inactivity_reminder_days: int = 5,
    ) -> None:
        self.db = db
        self.default_timezone = _validate_timezone(default_timezone)
        self.default_inactivity_reminder_days = _validate_inactivity_days(
            default_inactivity_reminder_days
        )

    # ------------------------------------------------------------------
    # Groups
    # ------------------------------------------------------------------

    async def ensure_group(
        self,
        telegram_chat_id: int,
        title: str = "",
        default_timezone: str | None = None,
    ) -> Group:
        tz = (
            _validate_timezone(default_timezone)
            if default_timezone is not None
            else self.default_timezone
        )
        now = int(time.time())
        async with self.db.write_transaction() as conn:
            cur = await conn.execute(
                "SELECT * FROM groups WHERE telegram_chat_id = ?",
                (telegram_chat_id,),
            )
            existing = await cur.fetchone()
            if existing is not None:
                if title and existing["title"] != title:
                    await conn.execute(
                        "UPDATE groups SET title = ? WHERE id = ?",
                        (title, existing["id"]),
                    )
                    cur = await conn.execute(
                        "SELECT * FROM groups WHERE id = ?", (existing["id"],)
                    )
                    existing = await cur.fetchone()
                return _row_to_group(existing)

            cur = await conn.execute(
                """
                INSERT INTO groups (telegram_chat_id, title, default_timezone, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (telegram_chat_id, title, tz, now),
            )
            group_id = cur.lastrowid
            cur = await conn.execute("SELECT * FROM groups WHERE id = ?", (group_id,))
            row = await cur.fetchone()
            assert row is not None
            return _row_to_group(row)

    async def get_group_by_id(self, group_id: int) -> Group | None:
        async with self.db.read_transaction() as conn:
            cur = await conn.execute("SELECT * FROM groups WHERE id = ?", (group_id,))
            row = await cur.fetchone()
            return _row_to_group(row) if row is not None else None

    async def get_group_by_chat_id(self, telegram_chat_id: int) -> Group | None:
        async with self.db.read_transaction() as conn:
            cur = await conn.execute(
                "SELECT * FROM groups WHERE telegram_chat_id = ?",
                (telegram_chat_id,),
            )
            row = await cur.fetchone()
            return _row_to_group(row) if row is not None else None

    async def list_groups_with_summary(self) -> list[GroupSummary]:
        """List all registered groups with active-trip metadata ordered by activity."""
        async with self.db.read_transaction() as conn:
            cur = await conn.execute(
                """
                SELECT
                    g.id,
                    g.telegram_chat_id,
                    g.title,
                    g.default_timezone,
                    g.created_at,
                    (
                        SELECT t.id
                        FROM trips t
                        WHERE t.group_id = g.id AND t.status = 'active'
                        LIMIT 1
                    ) AS active_trip_id,
                    (
                        SELECT t.name
                        FROM trips t
                        WHERE t.group_id = g.id AND t.status = 'active'
                        LIMIT 1
                    ) AS active_trip_name,
                    (
                        SELECT t.name
                        FROM trips t
                        WHERE t.group_id = g.id
                        ORDER BY t.start_at DESC, t.id DESC
                        LIMIT 1
                    ) AS latest_trip_name,
                    (
                        SELECT COUNT(*)
                        FROM trips t
                        WHERE t.group_id = g.id
                    ) AS trips_count,
                    COALESCE(
                        (
                            SELECT MAX(t.start_at)
                            FROM trips t
                            WHERE t.group_id = g.id
                        ),
                        g.created_at
                    ) AS last_activity_at
                FROM groups g
                ORDER BY
                    (active_trip_id IS NOT NULL) DESC,
                    last_activity_at DESC,
                    g.id DESC
                """
            )
            rows = await cur.fetchall()
            return [
                GroupSummary(
                    group=_row_to_group(r),
                    active_trip_id=(
                        int(r["active_trip_id"]) if r["active_trip_id"] is not None else None
                    ),
                    active_trip_name=(
                        str(r["active_trip_name"]) if r["active_trip_name"] is not None else None
                    ),
                    latest_trip_name=(
                        str(r["latest_trip_name"]) if r["latest_trip_name"] is not None else None
                    ),
                    trips_count=int(r["trips_count"]),
                    last_activity_at=int(r["last_activity_at"]),
                )
                for r in rows
            ]

    async def migrate_group_chat_id(
        self,
        old_chat_id: int,
        new_chat_id: int,
    ) -> Group | None:
        """Handle Telegram group -> supergroup migration without losing trips."""
        if old_chat_id == new_chat_id:
            return await self.get_group_by_chat_id(new_chat_id)

        async with self.db.write_transaction() as conn:
            cur_old = await conn.execute(
                "SELECT * FROM groups WHERE telegram_chat_id = ?", (old_chat_id,)
            )
            old_row = await cur_old.fetchone()
            if old_row is None:
                return None

            cur_new = await conn.execute(
                "SELECT * FROM groups WHERE telegram_chat_id = ?", (new_chat_id,)
            )
            new_row = await cur_new.fetchone()

            if new_row is None:
                await conn.execute(
                    "UPDATE groups SET telegram_chat_id = ? WHERE id = ?",
                    (new_chat_id, old_row["id"]),
                )
                cur = await conn.execute(
                    "SELECT * FROM groups WHERE id = ?", (old_row["id"],)
                )
                updated = await cur.fetchone()
                assert updated is not None
                return _row_to_group(updated)

            # Edge case: a placeholder group row for new_chat_id was created before the migration event.
            # Move trips from old group into new group if it doesn't violate single active trip.
            cur_new_active = await conn.execute(
                "SELECT id FROM trips WHERE group_id = ? AND status = 'active'",
                (new_row["id"],),
            )
            has_new_active = await cur_new_active.fetchone() is not None
            if has_new_active:
                # Close old active trips? Better: refuse merging two different active trips silently.
                cur_old_active = await conn.execute(
                    "SELECT id FROM trips WHERE group_id = ? AND status = 'active'",
                    (old_row["id"],),
                )
                if await cur_old_active.fetchone() is not None:
                    raise ConflictError(
                        "Невозможно мигрировать группу: в старом и новом чате есть активные поездки"
                    )

            await conn.execute(
                "UPDATE trips SET group_id = ? WHERE group_id = ?",
                (new_row["id"], old_row["id"]),
            )
            await conn.execute("DELETE FROM groups WHERE id = ?", (old_row["id"],))
            cur = await conn.execute(
                "SELECT * FROM groups WHERE id = ?", (new_row["id"],)
            )
            merged = await cur.fetchone()
            assert merged is not None
            return _row_to_group(merged)

    # ------------------------------------------------------------------
    # Trips
    # ------------------------------------------------------------------

    async def create_trip(
        self,
        *,
        group_id: int,
        name: str,
        created_by_user_id: int,
        timezone: str | None = None,
        start_at: int | None = None,
        copy_from_trip_id: int | None = None,
        inactivity_reminder_days: int | None = None,
    ) -> Trip:
        cleaned_name = name.strip()
        if not cleaned_name:
            raise DomainValidationError("Название поездки не может быть пустым")
        if len(cleaned_name) > 120:
            raise DomainValidationError("Название поездки слишком длинное (макс. 120 символов)")

        reminder_days = (
            self.default_inactivity_reminder_days
            if inactivity_reminder_days is None
            else _validate_inactivity_days(inactivity_reminder_days)
        )
        now = int(time.time()) if start_at is None else start_at

        async with self.db.write_transaction() as conn:
            cur_g = await conn.execute("SELECT * FROM groups WHERE id = ?", (group_id,))
            group_row = await cur_g.fetchone()
            if group_row is None:
                raise NotFoundError(f"Группа {group_id} не найдена")

            tz = _validate_timezone(timezone or group_row["default_timezone"])

            cur_active = await conn.execute(
                "SELECT id, name FROM trips WHERE group_id = ? AND status = 'active'",
                (group_id,),
            )
            active = await cur_active.fetchone()
            if active is not None:
                raise ConflictError(
                    f"Сперва завершите активную поездку «{active['name']}»"
                )

            cur = await conn.execute(
                """
                INSERT INTO trips (
                    group_id, name, status, timezone, created_by_user_id,
                    start_at, end_at, inactivity_reminder_days, inactivity_reminded_at
                )
                VALUES (?, ?, 'active', ?, ?, ?, NULL, ?, NULL)
                """,
                (group_id, cleaned_name, tz, created_by_user_id, now, reminder_days),
            )
            trip_id = cur.lastrowid
            assert trip_id is not None

            if copy_from_trip_id is not None:
                cur_prev = await conn.execute(
                    "SELECT id, group_id FROM trips WHERE id = ?",
                    (copy_from_trip_id,),
                )
                prev_trip = await cur_prev.fetchone()
                if prev_trip is None or prev_trip["group_id"] != group_id:
                    raise NotFoundError("Предыдущая поездка для копирования не найдена")

                cur_prev_members = await conn.execute(
                    """
                    SELECT tm.user_id, tm.display_name, (
                        SELECT mp.persons_x100
                        FROM member_periods mp
                        WHERE mp.trip_member_id = tm.id
                        ORDER BY mp.start_at DESC, mp.id DESC
                        LIMIT 1
                    ) AS last_persons_x100
                    FROM trip_members tm
                    WHERE tm.trip_id = ?
                    ORDER BY tm.id
                    """,
                    (copy_from_trip_id,),
                )
                for pm in await cur_prev_members.fetchall():
                    if pm["last_persons_x100"] is None:
                        continue
                    cur_m = await conn.execute(
                        """
                        INSERT INTO trip_members (trip_id, user_id, display_name, created_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (trip_id, pm["user_id"], pm["display_name"], now),
                    )
                    new_member_id = cur_m.lastrowid
                    await conn.execute(
                        """
                        INSERT INTO member_periods (trip_member_id, persons_x100, start_at, end_at)
                        VALUES (?, ?, ?, NULL)
                        """,
                        (new_member_id, pm["last_persons_x100"], now),
                    )

            cur_trip = await conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,))
            trip_row = await cur_trip.fetchone()
            assert trip_row is not None
            return _row_to_trip(trip_row)

    async def get_active_trip(self, group_id: int) -> Trip | None:
        async with self.db.read_transaction() as conn:
            cur = await conn.execute(
                "SELECT * FROM trips WHERE group_id = ? AND status = 'active'",
                (group_id,),
            )
            row = await cur.fetchone()
            return _row_to_trip(row) if row is not None else None

    async def get_trip(self, trip_id: int) -> Trip | None:
        async with self.db.read_transaction() as conn:
            cur = await conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,))
            row = await cur.fetchone()
            return _row_to_trip(row) if row is not None else None

    async def list_trips(self, group_id: int) -> list[Trip]:
        async with self.db.read_transaction() as conn:
            cur = await conn.execute(
                "SELECT * FROM trips WHERE group_id = ? ORDER BY start_at DESC, id DESC",
                (group_id,),
            )
            return [_row_to_trip(r) for r in await cur.fetchall()]

    async def update_trip(
        self,
        trip_id: int,
        *,
        name: str | None = None,
        timezone: str | None = None,
        inactivity_reminder_days: int | None = None,
    ) -> Trip:
        async with self.db.write_transaction() as conn:
            trip = await _require_active_trip(conn, trip_id)
            new_name = trip.name
            new_tz = trip.timezone
            new_reminder_days = trip.inactivity_reminder_days
            new_reminded_at = trip.inactivity_reminded_at

            if name is not None:
                cleaned = name.strip()
                if not cleaned:
                    raise DomainValidationError("Название поездки не может быть пустым")
                if len(cleaned) > 120:
                    raise DomainValidationError(
                        "Название поездки слишком длинное (макс. 120 символов)"
                    )
                new_name = cleaned

            if timezone is not None:
                new_tz = _validate_timezone(timezone)

            if inactivity_reminder_days is not None:
                validated_days = _validate_inactivity_days(inactivity_reminder_days)
                if validated_days != trip.inactivity_reminder_days:
                    new_reminder_days = validated_days
                    new_reminded_at = None

            await conn.execute(
                """
                UPDATE trips
                SET name = ?,
                    timezone = ?,
                    inactivity_reminder_days = ?,
                    inactivity_reminded_at = ?
                WHERE id = ?
                """,
                (new_name, new_tz, new_reminder_days, new_reminded_at, trip_id),
            )
            cur = await conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,))
            row = await cur.fetchone()
            assert row is not None
            return _row_to_trip(row)

    async def list_due_inactivity_trip_ids(
        self,
        *,
        now_ts: int | None = None,
    ) -> list[int]:
        """List active trip IDs currently eligible for a one-time inactivity reminder."""
        now = int(time.time()) if now_ts is None else now_ts
        due_ids: list[int] = []

        async with self.db.read_transaction() as conn:
            cur = await conn.execute(
                """
                SELECT
                    t.id AS trip_id,
                    t.start_at,
                    t.inactivity_reminder_days,
                    COALESCE(
                        (
                            SELECT MAX(e.created_at)
                            FROM expenses e
                            WHERE e.trip_id = t.id
                        ),
                        t.start_at
                    ) AS last_expense_at
                FROM trips t
                WHERE t.status = 'active'
                  AND t.inactivity_reminder_days > 0
                  AND t.inactivity_reminded_at IS NULL
                ORDER BY t.id ASC
                """
            )
            for row in await cur.fetchall():
                reminder_days = int(row["inactivity_reminder_days"])
                last_activity = max(int(row["start_at"]), int(row["last_expense_at"]))
                if now - last_activity >= reminder_days * 86_400:
                    due_ids.append(int(row["trip_id"]))

        return due_ids

    async def claim_trip_inactivity_reminder(
        self,
        trip_id: int,
        *,
        now_ts: int | None = None,
    ) -> DueInactivityReminder | None:
        """Atomically re-verify and claim one active trip for an inactivity reminder."""
        now = int(time.time()) if now_ts is None else now_ts

        async with self.db.write_transaction() as conn:
            cur = await conn.execute(
                """
                SELECT
                    t.id AS trip_id,
                    t.group_id,
                    t.name AS trip_name,
                    t.start_at,
                    t.inactivity_reminder_days,
                    g.telegram_chat_id,
                    COALESCE(
                        (
                            SELECT MAX(e.created_at)
                            FROM expenses e
                            WHERE e.trip_id = t.id
                        ),
                        t.start_at
                    ) AS last_expense_at,
                    (
                        SELECT COUNT(*)
                        FROM expenses e
                        WHERE e.trip_id = t.id
                          AND e.deleted_at IS NULL
                          AND e.needs_review = 1
                    ) AS needs_review_count
                FROM trips t
                JOIN groups g ON g.id = t.group_id
                WHERE t.id = ?
                  AND t.status = 'active'
                  AND t.inactivity_reminder_days > 0
                  AND t.inactivity_reminded_at IS NULL
                """,
                (trip_id,),
            )
            row = await cur.fetchone()
            if row is None:
                return None

            reminder_days = int(row["inactivity_reminder_days"])
            last_activity = max(int(row["start_at"]), int(row["last_expense_at"]))
            elapsed = now - last_activity
            if elapsed < reminder_days * 86_400:
                return None

            upd = await conn.execute(
                """
                UPDATE trips
                SET inactivity_reminded_at = ?
                WHERE id = ? AND status = 'active' AND inactivity_reminded_at IS NULL
                """,
                (now, trip_id),
            )
            if upd.rowcount != 1:
                return None

            return DueInactivityReminder(
                group_id=int(row["group_id"]),
                telegram_chat_id=int(row["telegram_chat_id"]),
                trip_id=int(row["trip_id"]),
                trip_name=str(row["trip_name"]),
                inactivity_reminder_days=reminder_days,
                idle_days=elapsed // 86_400,
                needs_review_count=int(row["needs_review_count"]),
            )

    async def close_trip(
        self,
        trip_id: int,
        *,
        end_at: int | None = None,
        force: bool = False,
    ) -> Trip:
        async with self.db.write_transaction() as conn:
            trip = await _require_active_trip(conn, trip_id)
            if not force:
                cur_rev = await conn.execute(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM expenses
                    WHERE trip_id = ? AND deleted_at IS NULL AND needs_review = 1
                    """,
                    (trip_id,),
                )
                rev_row = await cur_rev.fetchone()
                rev_count = int(rev_row["cnt"]) if rev_row is not None else 0
                if rev_count > 0:
                    raise ConflictError(
                        f"В поездке есть траты с пометкой «Уточнить» ({rev_count}). "
                        "Разберите их или подтвердите принудительное закрытие."
                    )

            close_ts = max(trip.start_at, int(time.time()) if end_at is None else end_at)
            await conn.execute(
                "UPDATE trips SET status = 'closed', end_at = ? WHERE id = ?",
                (close_ts, trip_id),
            )
            cur = await conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,))
            row = await cur.fetchone()
            assert row is not None
            return _row_to_trip(row)

    async def reopen_trip(self, trip_id: int) -> Trip:
        """Reopen a closed trip into active status when the group has no other active trip."""
        now = int(time.time())
        async with self.db.write_transaction() as conn:
            cur = await conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,))
            row = await cur.fetchone()
            if row is None:
                raise NotFoundError(f"Поездка {trip_id} не найдена")

            trip = _row_to_trip(row)
            if trip.status != "closed":
                raise ConflictError(f"Поездка «{trip.name}» уже активна")

            cur_active = await conn.execute(
                "SELECT id, name FROM trips WHERE group_id = ? AND status = 'active'",
                (trip.group_id,),
            )
            active = await cur_active.fetchone()
            if active is not None:
                raise ConflictError(
                    f"Сперва завершите активную поездку «{active['name']}»"
                )

            # Mark inactivity_reminded_at = now so reopening an old trip does not
            # immediately trigger a stale inactivity reminder; new expenses reset it.
            await conn.execute(
                """
                UPDATE trips
                SET status = 'active',
                    end_at = NULL,
                    inactivity_reminded_at = ?
                WHERE id = ? AND status = 'closed'
                """,
                (now, trip_id),
            )
            cur_upd = await conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,))
            upd_row = await cur_upd.fetchone()
            assert upd_row is not None
            return _row_to_trip(upd_row)

    # ------------------------------------------------------------------
    # Members & Periods
    # ------------------------------------------------------------------

    async def get_member_by_user_id(
        self, trip_id: int, user_id: int
    ) -> TripMember | None:
        async with self.db.read_transaction() as conn:
            cur = await conn.execute(
                "SELECT * FROM trip_members WHERE trip_id = ? AND user_id = ?",
                (trip_id, user_id),
            )
            row = await cur.fetchone()
            return _row_to_member(row) if row is not None else None

    async def get_active_period_for_user(
        self, trip_id: int, user_id: int, at_ts: int | None = None
    ) -> PeriodRow | None:
        check_ts = int(time.time()) if at_ts is None else at_ts
        async with self.db.read_transaction() as conn:
            cur = await conn.execute(
                """
                SELECT mp.*
                FROM member_periods mp
                JOIN trip_members tm ON tm.id = mp.trip_member_id
                WHERE tm.trip_id = ?
                  AND tm.user_id = ?
                  AND mp.start_at <= ?
                  AND (mp.end_at IS NULL OR ? < mp.end_at)
                LIMIT 1
                """,
                (trip_id, user_id, check_ts, check_ts),
            )
            row = await cur.fetchone()
            return _row_to_period(row) if row is not None else None

    async def get_member_periods(
        self, trip_id: int, user_id: int
    ) -> list[PeriodRow]:
        async with self.db.read_transaction() as conn:
            cur = await conn.execute(
                """
                SELECT mp.*
                FROM member_periods mp
                JOIN trip_members tm ON tm.id = mp.trip_member_id
                WHERE tm.trip_id = ? AND tm.user_id = ?
                ORDER BY mp.start_at ASC, mp.id ASC
                """,
                (trip_id, user_id),
            )
            return [_row_to_period(r) for r in await cur.fetchall()]

    async def count_active_expenses(self, trip_id: int) -> int:
        async with self.db.read_transaction() as conn:
            cur = await conn.execute(
                "SELECT COUNT(*) AS cnt FROM expenses WHERE trip_id = ? AND deleted_at IS NULL",
                (trip_id,),
            )
            row = await cur.fetchone()
            return int(row["cnt"]) if row is not None else 0

    async def join_trip(
        self,
        *,
        trip_id: int,
        user_id: int,
        display_name: str,
        persons_x100: int,
        start_at: int | None = None,
    ) -> tuple[TripMember, PeriodRow]:
        cleaned_name = display_name.strip() or f"User {user_id}"
        if persons_x100 <= 0:
            raise DomainValidationError("Доля участников должна быть больше нуля")

        now = int(time.time())
        period_start = now if start_at is None else start_at

        async with self.db.write_transaction() as conn:
            await _require_active_trip(conn, trip_id)

            cur_m = await conn.execute(
                "SELECT * FROM trip_members WHERE trip_id = ? AND user_id = ?",
                (trip_id, user_id),
            )
            member_row = await cur_m.fetchone()

            if member_row is None:
                cur_ins = await conn.execute(
                    """
                    INSERT INTO trip_members (trip_id, user_id, display_name, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (trip_id, user_id, cleaned_name, now),
                )
                member_id = cur_ins.lastrowid
                assert member_id is not None
                cur_m = await conn.execute(
                    "SELECT * FROM trip_members WHERE id = ?", (member_id,)
                )
                member_row = await cur_m.fetchone()
                assert member_row is not None
            else:
                member_id = member_row["id"]
                cur_open = await conn.execute(
                    """
                    SELECT id FROM member_periods
                    WHERE trip_member_id = ?
                      AND (end_at IS NULL OR (start_at <= ? AND ? < end_at))
                    LIMIT 1
                    """,
                    (member_id, period_start, period_start),
                )
                if await cur_open.fetchone() is not None:
                    raise ConflictError("Вы уже участвуете в этой поездке")

                cur_existing = await conn.execute(
                    "SELECT persons_x100, start_at, end_at FROM member_periods WHERE trip_member_id = ?",
                    (member_id,),
                )
                existing_periods = [
                    MemberPeriod(
                        member_id=member_id,
                        persons_x100=r["persons_x100"],
                        start_at=r["start_at"],
                        end_at=r["end_at"],
                    )
                    for r in await cur_existing.fetchall()
                ]
                existing_periods.append(
                    MemberPeriod(
                        member_id=member_id,
                        persons_x100=persons_x100,
                        start_at=period_start,
                        end_at=None,
                    )
                )
                try:
                    validate_member_periods(existing_periods)
                except CalculationError as exc:
                    raise DomainValidationError(str(exc)) from exc

            cur_p = await conn.execute(
                """
                INSERT INTO member_periods (trip_member_id, persons_x100, start_at, end_at)
                VALUES (?, ?, ?, NULL)
                """,
                (member_id, persons_x100, period_start),
            )
            period_id = cur_p.lastrowid
            await conn.execute(
                "UPDATE trip_members SET periods_version = periods_version + 1 WHERE id = ?",
                (member_id,),
            )
            cur_m_upd = await conn.execute(
                "SELECT * FROM trip_members WHERE id = ?", (member_id,)
            )
            member_row = await cur_m_upd.fetchone()
            assert member_row is not None
            cur_p_row = await conn.execute(
                "SELECT * FROM member_periods WHERE id = ?", (period_id,)
            )
            period_row = await cur_p_row.fetchone()
            assert period_row is not None

            return _row_to_member(member_row), _row_to_period(period_row)

    async def leave_trip(
        self,
        *,
        trip_id: int,
        user_id: int,
        end_at: int | None = None,
    ) -> PeriodRow:
        leave_ts = int(time.time()) if end_at is None else end_at

        async with self.db.write_transaction() as conn:
            await _require_active_trip(conn, trip_id)

            cur_m = await conn.execute(
                "SELECT id FROM trip_members WHERE trip_id = ? AND user_id = ?",
                (trip_id, user_id),
            )
            member_row = await cur_m.fetchone()
            if member_row is None:
                raise NotFoundError("Вы не участвуете в активной поездке")

            member_id = member_row["id"]
            cur_p = await conn.execute(
                """
                SELECT * FROM member_periods
                WHERE trip_member_id = ?
                  AND start_at <= ?
                  AND (end_at IS NULL OR ? < end_at)
                ORDER BY start_at DESC
                LIMIT 1
                """,
                (member_id, leave_ts, leave_ts),
            )
            active_period = await cur_p.fetchone()
            if active_period is None:
                raise ConflictError("Вы уже вышли из поездки")

            effective_end = (
                active_period["start_at"] + 1
                if leave_ts == active_period["start_at"]
                else leave_ts
            )
            if (
                active_period["end_at"] is not None
                and effective_end >= active_period["end_at"]
            ):
                raise ConflictError("Период участия уже заканчивается в этот момент")

            # Build prospective periods and ensure no by_family_auto expense becomes orphaned.
            all_periods = await _load_trip_periods(conn, trip_id)
            prospective: list[MemberPeriod] = []
            for p in all_periods:
                if (
                    p.member_id == member_id
                    and p.start_at == active_period["start_at"]
                    and p.end_at == active_period["end_at"]
                ):
                    prospective.append(
                        MemberPeriod(
                            member_id=p.member_id,
                            persons_x100=p.persons_x100,
                            start_at=p.start_at,
                            end_at=effective_end,
                        )
                    )
                else:
                    prospective.append(p)

            auto_expenses = await _load_active_auto_expenses(conn, trip_id)
            orphaned = find_orphaned_auto_expenses(prospective, auto_expenses)
            if orphaned:
                raise DomainValidationError(
                    "Нельзя выйти в этот момент: останутся общие траты без активных участников"
                )

            await conn.execute(
                "UPDATE member_periods SET end_at = ? WHERE id = ?",
                (effective_end, active_period["id"]),
            )
            await conn.execute(
                "UPDATE trip_members SET periods_version = periods_version + 1 WHERE id = ?",
                (member_id,),
            )
            cur_upd = await conn.execute(
                "SELECT * FROM member_periods WHERE id = ?", (active_period["id"],)
            )
            updated = await cur_upd.fetchone()
            assert updated is not None
            return _row_to_period(updated)

    async def update_member(
        self,
        *,
        trip_id: int,
        trip_member_id: int,
        display_name: str | None = None,
        periods: list[tuple[int, int, int | None]] | None = None,
        expected_periods_version: int | None = None,
    ) -> tuple[TripMember, list[PeriodRow] | None]:
        """Atomically rename a member and/or replace their periods in a single transaction."""
        cleaned_name: str | None = None
        if display_name is not None:
            cleaned_name = display_name.strip()
            if not cleaned_name:
                raise DomainValidationError("Имя семьи не может быть пустым")
            if len(cleaned_name) > 80:
                raise DomainValidationError("Имя семьи слишком длинное (макс. 80 символов)")

        async with self.db.write_transaction() as conn:
            await _require_active_trip(conn, trip_id)

            cur_m = await conn.execute(
                "SELECT * FROM trip_members WHERE id = ? AND trip_id = ?",
                (trip_member_id, trip_id),
            )
            member_row = await cur_m.fetchone()
            if member_row is None:
                raise NotFoundError("Участник поездки не найден")

            replacement: list[MemberPeriod] | None = None
            if periods is not None:
                if (
                    expected_periods_version is not None
                    and member_row["periods_version"] != expected_periods_version
                ):
                    raise ConflictError(
                        "Периоды участия этой семьи были изменены другим действием. "
                        "Обновите данные и попробуйте снова."
                    )

                replacement = [
                    MemberPeriod(
                        member_id=trip_member_id,
                        persons_x100=p_x100,
                        start_at=s_at,
                        end_at=e_at,
                    )
                    for p_x100, s_at, e_at in periods
                ]
                try:
                    validate_member_periods(replacement)
                except CalculationError as exc:
                    raise DomainValidationError(str(exc)) from exc

                existing_all = await _load_trip_periods(conn, trip_id)
                prospective = [
                    p for p in existing_all if p.member_id != trip_member_id
                ] + replacement

                auto_expenses = await _load_active_auto_expenses(conn, trip_id)
                orphaned = find_orphaned_auto_expenses(prospective, auto_expenses)
                if orphaned:
                    raise DomainValidationError(
                        "Правка интервалов запрещена: общие траты "
                        f"{orphaned} останутся без активных участников"
                    )

            # All validations passed — apply mutations atomically.
            if cleaned_name is not None:
                await conn.execute(
                    "UPDATE trip_members SET display_name = ? WHERE id = ? AND trip_id = ?",
                    (cleaned_name, trip_member_id, trip_id),
                )

            inserted: list[PeriodRow] | None = None
            if replacement is not None:
                await conn.execute(
                    "DELETE FROM member_periods WHERE trip_member_id = ?",
                    (trip_member_id,),
                )
                inserted = []
                for p in sorted(replacement, key=lambda x: x.start_at):
                    cur_ins = await conn.execute(
                        """
                        INSERT INTO member_periods (trip_member_id, persons_x100, start_at, end_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (trip_member_id, p.persons_x100, p.start_at, p.end_at),
                    )
                    assert cur_ins.lastrowid is not None
                    inserted.append(
                        PeriodRow(
                            id=cur_ins.lastrowid,
                            trip_member_id=trip_member_id,
                            persons_x100=p.persons_x100,
                            start_at=p.start_at,
                            end_at=p.end_at,
                        )
                    )
                await conn.execute(
                    "UPDATE trip_members SET periods_version = periods_version + 1 WHERE id = ?",
                    (trip_member_id,),
                )

            cur_upd = await conn.execute(
                "SELECT * FROM trip_members WHERE id = ?", (trip_member_id,)
            )
            updated_row = await cur_upd.fetchone()
            assert updated_row is not None
            return _row_to_member(updated_row), inserted

    async def replace_member_periods(
        self,
        *,
        trip_id: int,
        trip_member_id: int,
        periods: list[tuple[int, int, int | None]],
        expected_periods_version: int | None = None,
    ) -> list[PeriodRow]:
        """Atomically replace all periods of a member after validating no overlaps and no orphaned auto expenses."""
        _, inserted = await self.update_member(
            trip_id=trip_id,
            trip_member_id=trip_member_id,
            periods=periods,
            expected_periods_version=expected_periods_version,
        )
        assert inserted is not None
        return inserted

    async def rename_member(
        self, *, trip_id: int, trip_member_id: int, display_name: str
    ) -> TripMember:
        member, _ = await self.update_member(
            trip_id=trip_id,
            trip_member_id=trip_member_id,
            display_name=display_name,
        )
        return member

    # ------------------------------------------------------------------
    # Expenses
    # ------------------------------------------------------------------

    async def create_expense(
        self,
        *,
        trip_id: int,
        payer_member_id: int,
        created_by_user_id: int,
        amount_kopecks: int,
        description: str,
        spent_at: int | None = None,
        split_mode: SplitMode = SplitMode.BY_FAMILY_AUTO,
        shares: tuple[ExpenseShareInput, ...] = (),
        idempotency_key: str | None = None,
        source_message_id: int | None = None,
        source_chat_id: int | None = None,
        receipt_photo_file_id: str | None = None,
        needs_review: bool = False,
    ) -> tuple[ExpenseRow, bool]:
        """Create an expense atomically. Returns `(expense, created)` where `created=False` on duplicate."""
        cleaned_desc = description.strip()
        if not cleaned_desc:
            raise DomainValidationError("Описание траты не может быть пустым")
        if amount_kopecks == 0:
            raise DomainValidationError("Сумма траты не может быть равна нулю")

        now = int(time.time())
        ts = now if spent_at is None else spent_at
        review_flag = bool(needs_review)
        fingerprint = (
            _compute_idempotency_fingerprint(
                created_by_user_id=created_by_user_id,
                payer_member_id=payer_member_id,
                amount_kopecks=amount_kopecks,
                description=cleaned_desc,
                spent_at=spent_at,
                split_mode=split_mode,
                shares=shares,
                needs_review=review_flag,
            )
            if idempotency_key is not None
            else None
        )

        async with self.db.write_transaction() as conn:
            # 1. Check idempotency / source_message_id deduplication first.
            if idempotency_key is not None:
                cur_dup = await conn.execute(
                    """
                    SELECT id, created_by_user_id, deleted_at, idempotency_fingerprint
                    FROM expenses
                    WHERE trip_id = ? AND idempotency_key = ?
                    """,
                    (trip_id, idempotency_key),
                )
                dup = await cur_dup.fetchone()
                if dup is not None:
                    if dup["deleted_at"] is not None:
                        raise ConflictError(
                            "Эта трата уже была сохранена и затем удалена. Обновите список трат."
                        )
                    if dup["created_by_user_id"] != created_by_user_id or (
                        dup["idempotency_fingerprint"] is not None
                        and dup["idempotency_fingerprint"] != fingerprint
                    ):
                        raise ConflictError(
                            "Ключ идемпотентности уже использован для другой траты."
                        )
                    return await _fetch_expense_row(conn, dup["id"]), False

            effective_source_chat_id: int | None = None
            if source_message_id is not None:
                if source_chat_id is not None:
                    effective_source_chat_id = source_chat_id
                else:
                    cur_chat = await conn.execute(
                        """
                        SELECT g.telegram_chat_id
                        FROM trips t
                        JOIN groups g ON g.id = t.group_id
                        WHERE t.id = ?
                        """,
                        (trip_id,),
                    )
                    chat_row = await cur_chat.fetchone()
                    if chat_row is not None:
                        effective_source_chat_id = int(chat_row["telegram_chat_id"])

                if effective_source_chat_id is not None:
                    cur_dup = await conn.execute(
                        """
                        SELECT id FROM expenses
                        WHERE source_chat_id = ? AND source_message_id = ?
                        """,
                        (effective_source_chat_id, source_message_id),
                    )
                    dup = await cur_dup.fetchone()
                    if dup is not None:
                        return await _fetch_expense_row(conn, dup["id"]), False

            # 2. Verify trip is active.
            await _require_active_trip(conn, trip_id)

            # 3. Verify members and financial allocation invariants.
            cur_members = await conn.execute(
                "SELECT id FROM trip_members WHERE trip_id = ?", (trip_id,)
            )
            known_member_ids = {r["id"] for r in await cur_members.fetchall()}
            if payer_member_id not in known_member_ids:
                raise DomainValidationError("Плательщик не является участником поездки")

            periods = await _load_trip_periods(conn, trip_id)
            candidate = ExpenseInput(
                expense_id=0,
                payer_member_id=payer_member_id,
                amount_kopecks=amount_kopecks,
                spent_at=ts,
                split_mode=split_mode,
                shares=shares,
                description=cleaned_desc,
            )
            try:
                allocate_expense(candidate, periods, known_member_ids=known_member_ids)
            except CalculationError as exc:
                raise DomainValidationError(str(exc)) from exc

            # 4. Persist expense + shares + optional receipt photo_file_id.
            cur_ins = await conn.execute(
                """
                INSERT INTO expenses (
                    trip_id, payer_member_id, created_by_user_id,
                    amount_kopecks, description, spent_at, split_mode,
                    needs_review, version, idempotency_key, idempotency_fingerprint,
                    source_chat_id, source_message_id,
                    created_at, updated_at, deleted_at, deleted_by_user_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, NULL, NULL)
                """,
                (
                    trip_id,
                    payer_member_id,
                    created_by_user_id,
                    amount_kopecks,
                    cleaned_desc,
                    ts,
                    split_mode.value,
                    1 if review_flag else 0,
                    idempotency_key,
                    fingerprint,
                    effective_source_chat_id,
                    source_message_id,
                    now,
                    now,
                ),
            )
            expense_id = cur_ins.lastrowid
            assert expense_id is not None

            # Reset inactivity reminder state because the trip has new activity.
            await conn.execute(
                """
                UPDATE trips
                SET inactivity_reminded_at = NULL
                WHERE id = ? AND inactivity_reminded_at IS NOT NULL
                """,
                (trip_id,),
            )

            if split_mode != SplitMode.BY_FAMILY_AUTO:
                for share in shares:
                    await conn.execute(
                        """
                        INSERT INTO expense_shares (expense_id, trip_member_id, weight_x100, amount_kopecks)
                        VALUES (?, ?, ?, ?)
                        """,
                        (expense_id, share.member_id, share.weight_x100, share.amount_kopecks),
                    )

            if receipt_photo_file_id:
                await conn.execute(
                    """
                    INSERT INTO expense_receipts (expense_id, trip_id, photo_file_id, fetch_status, created_at)
                    VALUES (?, ?, ?, 'photo_only', ?)
                    """,
                    (expense_id, trip_id, receipt_photo_file_id, now),
                )

            return await _fetch_expense_row(conn, expense_id), True

    async def update_expense(
        self,
        *,
        trip_id: int,
        expense_id: int,
        expected_version: int,
        payer_member_id: int,
        amount_kopecks: int,
        description: str,
        spent_at: int,
        split_mode: SplitMode,
        shares: tuple[ExpenseShareInput, ...] = (),
        needs_review: bool | None = None,
    ) -> ExpenseRow:
        cleaned_desc = description.strip()
        if not cleaned_desc:
            raise DomainValidationError("Описание траты не может быть пустым")
        if amount_kopecks == 0:
            raise DomainValidationError("Сумма траты не может быть равна нулю")

        now = int(time.time())

        async with self.db.write_transaction() as conn:
            await _require_active_trip(conn, trip_id)

            cur = await conn.execute(
                "SELECT * FROM expenses WHERE id = ? AND trip_id = ?",
                (expense_id, trip_id),
            )
            existing = await cur.fetchone()
            if existing is None or existing["deleted_at"] is not None:
                raise NotFoundError("Трата не найдена или уже удалена")

            if existing["version"] != expected_version:
                raise ConflictError(
                    "Трата была изменена другим пользователем. Обновите данные и попробуйте снова."
                )

            cur_members = await conn.execute(
                "SELECT id FROM trip_members WHERE trip_id = ?", (trip_id,)
            )
            known_member_ids = {r["id"] for r in await cur_members.fetchall()}
            periods = await _load_trip_periods(conn, trip_id)

            candidate = ExpenseInput(
                expense_id=expense_id,
                payer_member_id=payer_member_id,
                amount_kopecks=amount_kopecks,
                spent_at=spent_at,
                split_mode=split_mode,
                shares=shares,
                description=cleaned_desc,
            )
            try:
                allocate_expense(candidate, periods, known_member_ids=known_member_ids)
            except CalculationError as exc:
                raise DomainValidationError(str(exc)) from exc

            effective_needs_review = (
                bool(existing["needs_review"])
                if needs_review is None
                else bool(needs_review)
            )

            await conn.execute(
                """
                UPDATE expenses
                SET payer_member_id = ?,
                    amount_kopecks = ?,
                    description = ?,
                    spent_at = ?,
                    split_mode = ?,
                    needs_review = ?,
                    version = version + 1,
                    updated_at = ?
                WHERE id = ? AND version = ?
                """,
                (
                    payer_member_id,
                    amount_kopecks,
                    cleaned_desc,
                    spent_at,
                    split_mode.value,
                    1 if effective_needs_review else 0,
                    now,
                    expense_id,
                    expected_version,
                ),
            )

            await conn.execute(
                "DELETE FROM expense_shares WHERE expense_id = ?", (expense_id,)
            )
            if split_mode != SplitMode.BY_FAMILY_AUTO:
                for share in shares:
                    await conn.execute(
                        """
                        INSERT INTO expense_shares (expense_id, trip_member_id, weight_x100, amount_kopecks)
                        VALUES (?, ?, ?, ?)
                        """,
                        (expense_id, share.member_id, share.weight_x100, share.amount_kopecks),
                    )

            return await _fetch_expense_row(conn, expense_id)

    async def soft_delete_expense(
        self,
        *,
        trip_id: int,
        expense_id: int,
        deleted_by_user_id: int,
        expected_version: int | None = None,
    ) -> ExpenseRow:
        now = int(time.time())
        async with self.db.write_transaction() as conn:
            await _require_active_trip(conn, trip_id)

            cur = await conn.execute(
                "SELECT * FROM expenses WHERE id = ? AND trip_id = ?",
                (expense_id, trip_id),
            )
            existing = await cur.fetchone()
            if existing is None or existing["deleted_at"] is not None:
                raise NotFoundError("Трата не найдена или уже удалена")

            if expected_version is not None and existing["version"] != expected_version:
                raise ConflictError(
                    "Трата была изменена другим пользователем. Обновите данные и попробуйте снова."
                )

            await conn.execute(
                """
                UPDATE expenses
                SET deleted_at = ?,
                    deleted_by_user_id = ?,
                    updated_at = ?,
                    version = version + 1
                WHERE id = ?
                """,
                (now, deleted_by_user_id, now, expense_id),
            )
            return await _fetch_expense_row(conn, expense_id)

    async def get_expense(self, trip_id: int, expense_id: int) -> ExpenseRow | None:
        async with self.db.read_transaction() as conn:
            cur = await conn.execute(
                "SELECT id FROM expenses WHERE id = ? AND trip_id = ? AND deleted_at IS NULL",
                (expense_id, trip_id),
            )
            row = await cur.fetchone()
            if row is None:
                return None
            return await _fetch_expense_row(conn, row["id"])

    async def get_expense_by_source_message(
        self,
        trip_id: int,
        source_message_id: int,
        *,
        source_chat_id: int | None = None,
    ) -> ExpenseRow | None:
        async with self.db.read_transaction() as conn:
            if source_chat_id is not None:
                cur = await conn.execute(
                    """
                    SELECT id FROM expenses
                    WHERE trip_id = ? AND source_chat_id = ? AND source_message_id = ? AND deleted_at IS NULL
                    """,
                    (trip_id, source_chat_id, source_message_id),
                )
            else:
                cur = await conn.execute(
                    """
                    SELECT id FROM expenses
                    WHERE trip_id = ? AND source_message_id = ? AND deleted_at IS NULL
                    """,
                    (trip_id, source_message_id),
                )
            row = await cur.fetchone()
            if row is None:
                return None
            return await _fetch_expense_row(conn, row["id"])

    # ------------------------------------------------------------------
    # Read snapshots & calculations
    # ------------------------------------------------------------------

    async def get_trip_snapshot(self, trip_id: int) -> TripSnapshot:
        async with self.db.read_transaction() as conn:
            cur_t = await conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,))
            t_row = await cur_t.fetchone()
            if t_row is None:
                raise NotFoundError(f"Поездка {trip_id} не найдена")
            trip = _row_to_trip(t_row)

            cur_m = await conn.execute(
                "SELECT * FROM trip_members WHERE trip_id = ? ORDER BY id",
                (trip_id,),
            )
            members = [_row_to_member(r) for r in await cur_m.fetchall()]

            cur_p = await conn.execute(
                """
                SELECT mp.*
                FROM member_periods mp
                JOIN trip_members tm ON tm.id = mp.trip_member_id
                WHERE tm.trip_id = ?
                ORDER BY mp.trip_member_id, mp.start_at, mp.id
                """,
                (trip_id,),
            )
            periods = [_row_to_period(r) for r in await cur_p.fetchall()]

            cur_e = await conn.execute(
                """
                SELECT e.*, r.photo_file_id
                FROM expenses e
                LEFT JOIN expense_receipts r ON r.expense_id = e.id
                WHERE e.trip_id = ? AND e.deleted_at IS NULL
                ORDER BY e.spent_at ASC, e.id ASC
                """,
                (trip_id,),
            )
            exp_rows = await cur_e.fetchall()

            cur_s = await conn.execute(
                """
                SELECT es.expense_id, es.trip_member_id, es.weight_x100, es.amount_kopecks
                FROM expense_shares es
                JOIN expenses e ON e.id = es.expense_id
                WHERE e.trip_id = ? AND e.deleted_at IS NULL
                ORDER BY es.expense_id, es.trip_member_id
                """,
                (trip_id,),
            )
            shares_by_expense: dict[int, list[ExpenseShareInput]] = {}
            for sr in await cur_s.fetchall():
                shares_by_expense.setdefault(sr["expense_id"], []).append(
                    ExpenseShareInput(
                        member_id=sr["trip_member_id"],
                        weight_x100=sr["weight_x100"],
                        amount_kopecks=sr["amount_kopecks"],
                    )
                )

            expenses = [
                ExpenseRow(
                    id=r["id"],
                    trip_id=r["trip_id"],
                    payer_member_id=r["payer_member_id"],
                    created_by_user_id=r["created_by_user_id"],
                    amount_kopecks=r["amount_kopecks"],
                    description=r["description"],
                    spent_at=r["spent_at"],
                    split_mode=SplitMode(r["split_mode"]),
                    version=r["version"],
                    idempotency_key=r["idempotency_key"],
                    source_message_id=r["source_message_id"],
                    created_at=r["created_at"],
                    updated_at=r["updated_at"],
                    deleted_at=r["deleted_at"],
                    deleted_by_user_id=r["deleted_by_user_id"],
                    shares=tuple(shares_by_expense.get(r["id"], ())),
                    receipt_photo_file_id=r["photo_file_id"],
                    needs_review=bool(r["needs_review"]),
                )
                for r in exp_rows
            ]

            return TripSnapshot(
                trip=trip,
                members=members,
                periods=periods,
                expenses=expenses,
            )

    async def calculate_trip_by_id(
        self, trip_id: int
    ) -> tuple[TripSnapshot, TripCalculation]:
        snapshot = await self.get_trip_snapshot(trip_id)
        calc_members = [
            MemberInfo(
                member_id=m.id,
                user_id=m.user_id,
                display_name=m.display_name,
            )
            for m in snapshot.members
        ]
        calc_periods = [
            MemberPeriod(
                member_id=p.trip_member_id,
                persons_x100=p.persons_x100,
                start_at=p.start_at,
                end_at=p.end_at,
            )
            for p in snapshot.periods
        ]
        calc_expenses = [
            ExpenseInput(
                expense_id=e.id,
                payer_member_id=e.payer_member_id,
                amount_kopecks=e.amount_kopecks,
                spent_at=e.spent_at,
                split_mode=e.split_mode,
                shares=e.shares,
                description=e.description,
            )
            for e in snapshot.expenses
        ]
        result = calculate_trip(
            members=calc_members,
            periods=calc_periods,
            expenses=calc_expenses,
        )
        return snapshot, result

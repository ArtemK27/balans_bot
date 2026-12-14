"""Integration tests for aiosqlite WAL database, migrations, and TripRepository."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest

from backend.calc import ExpenseShareInput, SplitMode
from backend.db import Database
from backend.repository import (
    ConflictError,
    DomainValidationError,
    NotFoundError,
    TripRepository,
)


async def test_wal_pragmas_and_idempotent_migrations(db: Database) -> None:
    assert await db.health_check() is True

    async with db.read_transaction() as conn:
        cur = await conn.execute("PRAGMA journal_mode;")
        mode = (await cur.fetchone())[0]
        assert str(mode).lower() == "wal"

        cur = await conn.execute("PRAGMA foreign_keys;")
        assert (await cur.fetchone())[0] == 1

        cur = await conn.execute("SELECT version FROM schema_migrations ORDER BY version;")
        versions = [r["version"] for r in await cur.fetchall()]
        assert versions == [
            "001_init.sql",
            "002_hardening.sql",
            "003_review_and_inactivity.sql",
        ]

    async with db.write_transaction() as conn:
        cur = await conn.execute("PRAGMA synchronous;")
        assert (await cur.fetchone())[0] == 2  # FULL

    # Re-running migrations is a no-op.
    assert await db.apply_migrations() == []


async def test_failed_migration_rolls_back_atomically(tmp_path: Path) -> None:
    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    (mig_dir / "001_bad.sql").write_text(
        """
        CREATE TABLE good_table (id INTEGER PRIMARY KEY);
        CREATE TABLE broken_table (id INVALID_SYNTAX (((;
        """,
        encoding="utf-8",
    )
    bad_db = Database(tmp_path / "bad.db", mig_dir)
    with pytest.raises(sqlite3.Error):
        await bad_db.connect()
    await bad_db.close()

    # Re-open without migrations to verify good_table was rolled back.
    check_db = Database(tmp_path / "bad.db", tmp_path / "empty_migs")
    await check_db.connect()
    try:
        async with check_db.read_transaction() as conn:
            cur = await conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='good_table'"
            )
            assert await cur.fetchone() is None
    finally:
        await check_db.close()


async def test_group_isolation_and_single_active_trip(repo: TripRepository) -> None:
    g1 = await repo.ensure_group(-1001, "Группа 1")
    g2 = await repo.ensure_group(-1002, "Группа 2")

    t1 = await repo.create_trip(group_id=g1.id, name="Алтай", created_by_user_id=1)
    t2 = await repo.create_trip(group_id=g2.id, name="Байкал", created_by_user_id=2)
    assert t1.id != t2.id

    with pytest.raises(ConflictError):
        await repo.create_trip(group_id=g1.id, name="Вторая активная", created_by_user_id=1)

    await repo.close_trip(t1.id)
    t1_next = await repo.create_trip(group_id=g1.id, name="Камчатка", created_by_user_id=1)
    assert t1_next.status == "active"


async def test_group_chat_id_migration(repo: TripRepository) -> None:
    g = await repo.ensure_group(-500, "Обычная группа")
    trip = await repo.create_trip(group_id=g.id, name="Море", created_by_user_id=10)

    migrated = await repo.migrate_group_chat_id(-500, -1001234567890)
    assert migrated is not None
    assert migrated.id == g.id
    assert migrated.telegram_chat_id == -1001234567890

    active = await repo.get_active_trip(migrated.id)
    assert active is not None and active.id == trip.id


async def test_group_chat_id_migration_with_preexisting_placeholder(repo: TripRepository) -> None:
    g_old = await repo.ensure_group(-600, "Старая группа")
    trip = await repo.create_trip(group_id=g_old.id, name="Лес", created_by_user_id=10)
    # Simulate placeholder created for new supergroup before migrate event arrived.
    g_new = await repo.ensure_group(-100999, "Супергруппа")

    merged = await repo.migrate_group_chat_id(-600, -100999)
    assert merged is not None
    assert merged.id == g_new.id
    active = await repo.get_active_trip(merged.id)
    assert active is not None and active.id == trip.id


async def test_join_leave_rejoin_and_orphan_protection(repo: TripRepository) -> None:
    g = await repo.ensure_group(-100, "Тест")
    trip = await repo.create_trip(group_id=g.id, name="Поход", created_by_user_id=1, start_at=1000)

    m1, p1 = await repo.join_trip(
        trip_id=trip.id, user_id=1, display_name="Иван", persons_x100=200, start_at=1000
    )
    assert p1.persons_x100 == 200

    # Duplicate active join rejected.
    with pytest.raises(ConflictError):
        await repo.join_trip(
            trip_id=trip.id, user_id=1, display_name="Иван", persons_x100=200, start_at=1100
        )

    # Add an auto expense at t=1500.
    _exp, created = await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=m1.id,
        created_by_user_id=1,
        amount_kopecks=1000_00,
        description="Еда",
        spent_at=1500,
    )
    assert created is True

    # Leaving at t=1400 (before expense at 1500) would orphan the auto expense -> REJECTED!
    with pytest.raises(DomainValidationError):
        await repo.leave_trip(trip_id=trip.id, user_id=1, end_at=1400)

    # Replacing periods with empty list would also orphan -> REJECTED!
    with pytest.raises(DomainValidationError):
        await repo.replace_member_periods(trip_id=trip.id, trip_member_id=m1.id, periods=[])

    # Leaving at t=1600 (after expense at 1500) succeeds!
    closed_p = await repo.leave_trip(trip_id=trip.id, user_id=1, end_at=1600)
    assert closed_p.end_at == 1600

    # Rejoining at t=1600 (adjacent half-open [1000, 1600) and [1600, None)) succeeds!
    _, p2 = await repo.join_trip(
        trip_id=trip.id, user_id=1, display_name="Иван", persons_x100=250, start_at=1600
    )
    assert p2.start_at == 1600 and p2.persons_x100 == 250


async def test_expense_idempotency_optimistic_lock_and_soft_delete(repo: TripRepository) -> None:
    g = await repo.ensure_group(-200, "Тест")
    trip = await repo.create_trip(group_id=g.id, name="Дача", created_by_user_id=1, start_at=1000)
    m1, _ = await repo.join_trip(
        trip_id=trip.id, user_id=1, display_name="A", persons_x100=200, start_at=1000
    )
    m2, _ = await repo.join_trip(
        trip_id=trip.id, user_id=2, display_name="B", persons_x100=200, start_at=1000
    )

    # Idempotency key deduplication (Mini App retry on flaky internet).
    e1, created1 = await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=m1.id,
        created_by_user_id=1,
        amount_kopecks=2000_00,
        description="Шашлык",
        spent_at=1200,
        idempotency_key="uuid-123",
        receipt_photo_file_id="AgACAgIAAxkBAAI",
    )
    e1_dup, created2 = await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=m1.id,
        created_by_user_id=1,
        amount_kopecks=2000_00,
        description="Шашлык",
        spent_at=1200,
        idempotency_key="uuid-123",
    )
    assert created1 is True
    assert created2 is False
    assert e1_dup.id == e1.id
    assert e1.receipt_photo_file_id == "AgACAgIAAxkBAAI"

    # source_message_id deduplication (chat /a).
    e2, c1 = await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=m2.id,
        created_by_user_id=2,
        amount_kopecks=500_00,
        description="Вода",
        spent_at=1300,
        source_message_id=777,
    )
    e2_dup, c2 = await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=m2.id,
        created_by_user_id=2,
        amount_kopecks=500_00,
        description="Вода",
        spent_at=1300,
        source_message_id=777,
    )
    assert c1 is True and c2 is False and e2_dup.id == e2.id

    found_by_msg = await repo.get_expense_by_source_message(trip.id, 777)
    assert found_by_msg is not None and found_by_msg.id == e2.id

    # Optimistic locking on update.
    updated = await repo.update_expense(
        trip_id=trip.id,
        expense_id=e1.id,
        expected_version=1,
        payer_member_id=m1.id,
        amount_kopecks=2400_00,
        description="Шашлык + уголь",
        spent_at=1200,
        split_mode=SplitMode.EXACT_AMOUNTS,
        shares=(
            ExpenseShareInput(m1.id, amount_kopecks=1400_00),
            ExpenseShareInput(m2.id, amount_kopecks=1000_00),
        ),
    )
    assert updated.version == 2
    assert updated.amount_kopecks == 2400_00

    # Stale version fails with ConflictError.
    with pytest.raises(ConflictError):
        await repo.update_expense(
            trip_id=trip.id,
            expense_id=e1.id,
            expected_version=1,
            payer_member_id=m1.id,
            amount_kopecks=100_00,
            description="Устаревшая правка",
            spent_at=1200,
            split_mode=SplitMode.BY_FAMILY_AUTO,
        )

    # Soft delete hides from snapshot & calculation, preserves DB row.
    deleted = await repo.soft_delete_expense(
        trip_id=trip.id,
        expense_id=e2.id,
        deleted_by_user_id=2,
        expected_version=1,
    )
    assert deleted.deleted_at is not None
    assert deleted.deleted_by_user_id == 2

    snapshot, calc = await repo.calculate_trip_by_id(trip.id)
    assert [e.id for e in snapshot.expenses] == [e1.id]
    assert calc.total_kopecks == 2400_00
    assert calc.balances[m1.id].balance_kopecks == 1000_00
    assert calc.balances[m2.id].balance_kopecks == -1000_00

    # Deleting again raises NotFoundError.
    with pytest.raises(NotFoundError):
        await repo.soft_delete_expense(
            trip_id=trip.id, expense_id=e2.id, deleted_by_user_id=2
        )


async def test_closed_trip_blocks_all_mutations_and_copy_members(repo: TripRepository) -> None:
    g = await repo.ensure_group(-300, "Архив")
    t1 = await repo.create_trip(group_id=g.id, name="Поездка 1", created_by_user_id=1, start_at=1000)
    m1, _ = await repo.join_trip(
        trip_id=t1.id, user_id=1, display_name="Ивановы", persons_x100=250, start_at=1000
    )
    await repo.join_trip(
        trip_id=t1.id, user_id=2, display_name="Петровы", persons_x100=150, start_at=1000
    )
    await repo.close_trip(t1.id, end_at=2000)

    # Mutations on closed trip are forbidden.
    with pytest.raises(DomainValidationError):
        await repo.create_expense(
            trip_id=t1.id,
            payer_member_id=m1.id,
            created_by_user_id=1,
            amount_kopecks=100_00,
            description="Поздно",
            spent_at=1500,
        )
    with pytest.raises(DomainValidationError):
        await repo.join_trip(
            trip_id=t1.id, user_id=3, display_name="Новый", persons_x100=100, start_at=1500
        )

    # Copy members from closed trip into new trip.
    t2 = await repo.create_trip(
        group_id=g.id,
        name="Поездка 2",
        created_by_user_id=1,
        start_at=3000,
        copy_from_trip_id=t1.id,
    )
    snap = await repo.get_trip_snapshot(t2.id)
    assert [(m.display_name, m.user_id) for m in snap.members] == [
        ("Ивановы", 1),
        ("Петровы", 2),
    ]
    assert [p.persons_x100 for p in snap.periods] == [250, 150]


async def test_concurrent_writes_serialized_without_sqlite_busy(repo: TripRepository) -> None:
    g = await repo.ensure_group(-400, "Нагрузка")
    trip = await repo.create_trip(group_id=g.id, name="Стресс", created_by_user_id=1, start_at=1000)
    m1, _ = await repo.join_trip(
        trip_id=trip.id, user_id=1, display_name="A", persons_x100=200, start_at=1000
    )

    async def add_one(idx: int) -> None:
        await repo.create_expense(
            trip_id=trip.id,
            payer_member_id=m1.id,
            created_by_user_id=1,
            amount_kopecks=100_00 + idx,
            description=f"Покупка #{idx}",
            spent_at=1100 + idx,
            idempotency_key=f"key-{idx}",
        )

    await asyncio.gather(*(add_one(i) for i in range(40)))
    snap, calc = await repo.calculate_trip_by_id(trip.id)
    assert len(snap.expenses) == 40
    assert calc.total_kopecks == sum(100_00 + i for i in range(40))

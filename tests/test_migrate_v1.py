"""Tests for legacy v1 -> v2 SQLite migration and automated balance reconciliation."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from backend.db import Database
from backend.migrate_v1 import (
    LEGACY_INF_END_DATE,
    format_reconciliation_report,
    migrate_v1_to_v2,
    verify_migration,
)
from backend.repository import TripRepository


def _create_legacy_v1_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE trips (
                id INTEGER PRIMARY KEY,
                chat_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                owner INTEGER NOT NULL,
                active INTEGER NOT NULL,
                start_date INTEGER NULL,
                end_date INTEGER NULL
            );
            CREATE TABLE members (
                id INTEGER PRIMARY KEY,
                chat_id INTEGER NOT NULL,
                trip_id INTEGRE NOT NULL,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                persons REAL NOT NULL,
                start_date INTEGER NULL,
                end_date INTEGER NULL
            );
            CREATE TABLE members_old (
                id INTEGER PRIMARY KEY,
                chat_id INTEGER NOT NULL,
                trip_id INTEGRE NOT NULL,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                persons INTEGER NOT NULL,
                start_date INTEGER NULL,
                end_date INTEGER NULL
            );
            CREATE TABLE spendings (
                id INTEGER PRIMARY KEY,
                chat_id INTEGER NOT NULL,
                trip_id INTEGRE NOT NULL,
                user_id INTEGER NOT NULL,
                date INTEGER NULL,
                sum REAL NOT NULL,
                description TEXT NOT NULL,
                distribution TEXT NULL
            );
            """
        )

        # Group 1 (-1002263911996): closed trip #1 (with early leave), closed trip #2 (fractional + distribution),
        # and active trip #3 (with -2000 refund).
        # Group 2 (-1002515513878): closed trip #4.
        conn.executemany(
            "INSERT INTO trips (id, chat_id, name, owner, active, start_date, end_date) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (1, -1002263911996, "Байкальск", 10, 0, 1000, 5000),
                (2, -1002263911996, "Бухта Лукина", 10, 0, 6000, 9000),
                (3, -1002263911996, "ГЛК Арсеньев", 10, 1, 10000, None),
                (4, -1002515513878, "Холдоми", 20, 0, 2000, 4000),
            ],
        )

        conn.executemany(
            """
            INSERT INTO members (id, chat_id, trip_id, user_id, name, persons, start_date, end_date)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                # Trip 1: user 10 stays open, user 11 leaves at 3000
                (1, -1002263911996, 1, 10, "Aleksey", 1.0, 1000, LEGACY_INF_END_DATE),
                (2, -1002263911996, 1, 11, "Артем", 3.0, 1500, 3000),
                # Trip 2: fractional 2.5
                (3, -1002263911996, 2, 10, "Aleksey", 2.0, 6000, LEGACY_INF_END_DATE),
                (4, -1002263911996, 2, 20, "Dmitry", 2.0, 6000, LEGACY_INF_END_DATE),
                (5, -1002263911996, 2, 30, "Максим", 2.5, 6000, LEGACY_INF_END_DATE),
                # Trip 3: active with refund
                (6, -1002263911996, 3, 10, "Aleksey", 2.0, 10000, LEGACY_INF_END_DATE),
                (7, -1002263911996, 3, 30, "Максим", 4.0, 10000, LEGACY_INF_END_DATE),
                (8, -1002263911996, 3, 20, "Dmitry", 4.0, 10000, LEGACY_INF_END_DATE),
                # Trip 4: second group
                (9, -1002515513878, 4, 20, "Dmitry", 4.0, 2000, LEGACY_INF_END_DATE),
                (10, -1002515513878, 4, 30, "Максим", 4.0, 2000, LEGACY_INF_END_DATE),
            ],
        )

        # Stale backup table with old integer persons=3 — must be completely ignored.
        conn.execute(
            """
            INSERT INTO members_old (id, chat_id, trip_id, user_id, name, persons, start_date, end_date)
            VALUES (5, -1002263911996, 2, 30, 'Максим', 3, 6000, ?)
            """,
            (LEGACY_INF_END_DATE,),
        )

        dist_cafe = json.dumps(
            [
                {"user_id": 10, "name": "Aleksey", "persons": 2},
                {"user_id": 30, "name": "Максим", "persons": 3},
                {"user_id": 20, "name": "Dmitry", "persons": 0},
            ],
            ensure_ascii=False,
        )

        conn.executemany(
            """
            INSERT INTO spendings (id, chat_id, trip_id, user_id, date, sum, description, distribution)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                # Trip 1: one while both active, one after Артем left
                (1, -1002263911996, 1, 10, 2000, 4000.0, "продукты", ""),
                (2, -1002263911996, 1, 10, 3500, 1000.0, "дорога", ""),
                # Trip 2: auto with 2.5 + custom distribution with 0 weight
                (3, -1002263911996, 2, 10, 7000, 6500.0, "еда", ""),
                (4, -1002263911996, 2, 30, 7500, 5000.0, "кафе", dist_cafe),
                # Trip 3: apartment + -2000 deposit refund
                (5, -1002263911996, 3, 30, 11000, 53600.0, "квартира", None),
                (6, -1002263911996, 3, 30, 12000, -2000.0, "депозит квартира", None),
                # Trip 4: second group
                (7, -1002515513878, 4, 20, 2500, 8000.0, "подъемники", ""),
            ],
        )
        conn.commit()
    finally:
        conn.close()


async def test_migrate_v1_to_v2_and_reconcile_close_active(tmp_path: Path) -> None:
    src = tmp_path / "legacy.db"
    dst = tmp_path / "migrated.db"
    migrations_dir = Path(__file__).resolve().parent.parent / "migrations"
    _create_legacy_v1_db(src)

    result = await migrate_v1_to_v2(
        src_path=src,
        dst_path=dst,
        migrations_dir=migrations_dir,
        timezone_name="Asia/Vladivostok",
        close_active=True,
        overwrite=True,
    )

    assert result.groups_count == 2
    assert result.trips_count == 4
    assert result.members_count == 10
    assert result.periods_count == 10
    assert result.expenses_count == 7

    # Single-file check: DELETE journal mode, no -wal / -shm sidecars.
    assert not Path(f"{dst}-wal").exists()
    assert not Path(f"{dst}-shm").exists()
    chk = sqlite3.connect(dst)
    try:
        mode = chk.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "delete"
    finally:
        chk.close()

    reports = verify_migration(src_path=src, dst_path=dst, trip_id_map=result.trip_id_map)
    assert len(reports) == 4
    assert all(not r.errors for r in reports)
    for rep in reports:
        assert rep.status == "closed"
        for m in rep.members:
            assert abs(m.diff_kopecks) <= 1.0

    # Verify Trip 3 has exact -2000 RUB refund and end_at=12000, and DB opens cleanly with 0 pending migrations.
    rendered = format_reconciliation_report(reports)
    assert "ГЛК Арсеньев" in rendered

    db = Database(db_path=dst, migrations_dir=migrations_dir)
    await db.connect()
    try:
        assert await db.apply_migrations() == []
        repo = TripRepository(db, default_timezone="Asia/Vladivostok")
        trip3_id = result.trip_id_map[3]
        snap3, calc3 = await repo.calculate_trip_by_id(trip3_id)
        assert snap3.trip.status == "closed"
        assert snap3.trip.end_at == 12000
        assert [e.amount_kopecks for e in snap3.expenses] == [53600_00, -2000_00]
        assert calc3.total_kopecks == 51600_00
    finally:
        await db.close()


async def test_migrate_v1_to_v2_keep_active_suppresses_stale_reminder(tmp_path: Path) -> None:
    src = tmp_path / "legacy.db"
    dst = tmp_path / "migrated_active.db"
    migrations_dir = Path(__file__).resolve().parent.parent / "migrations"
    _create_legacy_v1_db(src)

    result = await migrate_v1_to_v2(
        src_path=src,
        dst_path=dst,
        migrations_dir=migrations_dir,
        timezone_name="Asia/Vladivostok",
        close_active=False,
        overwrite=True,
    )

    db = Database(db_path=dst, migrations_dir=migrations_dir)
    await db.connect()
    try:
        repo = TripRepository(db, default_timezone="Asia/Vladivostok")
        trip3 = await repo.get_trip(result.trip_id_map[3])
        assert trip3 is not None
        assert trip3.status == "active"
        assert trip3.end_at is None
        assert trip3.inactivity_reminded_at is not None
    finally:
        await db.close()

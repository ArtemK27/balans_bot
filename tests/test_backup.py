"""Tests for SQLite online backup API, gzip integrity, rotation, and BackupSink."""

from __future__ import annotations

import gzip
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from backend.backup import (
    BackupService,
    seconds_until_next_utc_time,
)
from backend.db import Database
from backend.repository import TripRepository


class _RecordingSink:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.uploads: list[tuple[Path, str]] = []

    async def upload(self, archive_path: Path, caption: str) -> None:
        if self.fail:
            raise RuntimeError("Simulated sink failure")
        self.uploads.append((archive_path, caption))


async def test_online_backup_is_valid_restorable_sqlite_and_rotates(
    db: Database,
    repo: TripRepository,
    tmp_path: Path,
) -> None:
    # Populate data in active WAL database.
    g = await repo.ensure_group(-700, "Бэкап-группа")
    trip = await repo.create_trip(
        group_id=g.id, name="Поездка для бэкапа", created_by_user_id=1, start_at=1000
    )
    m1, _ = await repo.join_trip(
        trip_id=trip.id, user_id=1, display_name="Алексей", persons_x100=200, start_at=1000
    )
    await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=m1.id,
        created_by_user_id=1,
        amount_kopecks=1234_56,
        description="Продукты",
        spent_at=1100,
    )

    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()

    # Create a fake 20-day-old backup file that should be rotated out.
    old_file = backup_dir / "balans_20200101_000000Z.db.gz"
    old_file.write_bytes(b"old-data")
    old_ts = (datetime.now(UTC) - timedelta(days=20)).timestamp()
    os.utime(old_file, (old_ts, old_ts))

    ok_sink = _RecordingSink()
    bad_sink = _RecordingSink(fail=True)
    service = BackupService(
        db_path=db.db_path,
        backup_dir=backup_dir,
        retention_days=14,
        sinks=[ok_sink, bad_sink],
    )

    result = await service.run_backup(reason="test")
    assert result.archive_path.exists()
    assert result.size_bytes > 0
    assert old_file in result.deleted_old_files
    assert not old_file.exists()
    assert len(ok_sink.uploads) == 1
    assert len(result.sink_errors) == 1  # bad_sink failure captured without aborting

    # Verify the .db.gz decompresses to a clean, self-contained SQLite DB with all rows intact.
    restored_path = tmp_path / "restored.db"
    with gzip.open(result.archive_path, "rb") as f_in:
        restored_path.write_bytes(f_in.read())

    conn = sqlite3.connect(str(restored_path))
    try:
        integrity = conn.execute("PRAGMA integrity_check;").fetchone()[0]
        assert integrity == "ok"
        desc, amount = conn.execute(
            "SELECT description, amount_kopecks FROM expenses"
        ).fetchone()
        assert desc == "Продукты"
        assert amount == 1234_56
    finally:
        conn.close()


def test_seconds_until_next_utc_time() -> None:
    now_before = datetime(2026, 7, 15, 2, 30, 0, tzinfo=UTC)
    assert seconds_until_next_utc_time(3, 0, now=now_before) == 1800.0

    now_after = datetime(2026, 7, 15, 3, 10, 0, tzinfo=UTC)
    assert seconds_until_next_utc_time(3, 0, now=now_after) == 23 * 3600 + 50 * 60

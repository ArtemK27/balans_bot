"""Consistent SQLite online backup, gzip compression, local rotation, and pluggable BackupSink."""

from __future__ import annotations

import asyncio
import gzip
import logging
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from aiogram import Bot
from aiogram.types import FSInputFile

logger = logging.getLogger(__name__)


class BackupSink(Protocol):
    """Abstract destination for uploading compressed database backups."""

    async def upload(self, archive_path: Path, caption: str) -> None:
        """Upload or deliver a compressed .db.gz backup."""


@dataclass(frozen=True, slots=True)
class BackupResult:
    archive_path: Path
    size_bytes: int
    deleted_old_files: list[Path]
    sink_errors: list[str]


class TelegramBackupSink:
    """Delivers .db.gz backups to a configured Telegram chat (BACKUP_CHAT_ID)."""

    def __init__(self, bot: Bot, chat_id: int) -> None:
        self.bot = bot
        self.chat_id = chat_id

    async def upload(self, archive_path: Path, caption: str) -> None:
        document = FSInputFile(path=archive_path, filename=archive_path.name)
        await self.bot.send_document(
            chat_id=self.chat_id,
            document=document,
            caption=caption,
        )


def _create_online_backup_sync(db_path: Path, backup_dir: Path, timestamp_str: str) -> Path:
    """Create a consistent SQLite snapshot using the Online Backup API and compress to .db.gz."""
    if not db_path.is_file():
        raise FileNotFoundError(f"Исходный файл БД не найден: {db_path}")

    backup_dir.mkdir(parents=True, exist_ok=True)
    raw_snapshot = backup_dir / f"balans_{timestamp_str}.db"
    gz_path = backup_dir / f"balans_{timestamp_str}.db.gz"
    tmp_gz = backup_dir / f".balans_{timestamp_str}.db.gz.tmp"

    # Open source via URI mode=rw so SQLite never silently creates an empty DB if missing,
    # while still working reliably with WAL (-shm/-wal).
    src_uri = f"{db_path.resolve().as_uri()}?mode=rw"

    try:
        src_conn = sqlite3.connect(src_uri, uri=True, timeout=10.0)
        try:
            dst_conn = sqlite3.connect(str(raw_snapshot))
            try:
                src_conn.backup(dst_conn)
                cur = dst_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
                )
                if cur.fetchone() is None:
                    raise RuntimeError(
                        "Резервная копия не содержит таблицы schema_migrations (пустая или повреждённая БД)"
                    )
            finally:
                dst_conn.close()
        finally:
            src_conn.close()

        with raw_snapshot.open("rb") as f_in, gzip.open(tmp_gz, "wb", compresslevel=6) as f_out:
            shutil.copyfileobj(f_in, f_out)
        tmp_gz.replace(gz_path)
    finally:
        raw_snapshot.unlink(missing_ok=True)
        tmp_gz.unlink(missing_ok=True)

    return gz_path


def _rotate_backups_sync(
    backup_dir: Path,
    retention_days: int,
    *,
    now: datetime | None = None,
) -> list[Path]:
    """Delete local .db.gz backups older than retention_days."""
    if not backup_dir.exists() or retention_days < 0:
        return []

    cutoff = (now or datetime.now(UTC)) - timedelta(days=retention_days)
    cutoff_ts = cutoff.timestamp()
    removed: list[Path] = []

    for path in sorted(backup_dir.glob("balans_*.db.gz")):
        try:
            if path.stat().st_mtime < cutoff_ts:
                path.unlink()
                removed.append(path)
        except OSError as exc:
            logger.warning("Failed to rotate old backup %s: %s", path, exc)

    return removed


class BackupService:
    """Orchestrates SQLite online backups, local rotation, and delivery to BackupSinks."""

    def __init__(
        self,
        *,
        db_path: Path,
        backup_dir: Path,
        retention_days: int = 14,
        sinks: list[BackupSink] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.backup_dir = Path(backup_dir)
        self.retention_days = retention_days
        self.sinks: list[BackupSink] = list(sinks or [])
        self._lock = asyncio.Lock()

    async def run_backup(self, *, reason: str = "scheduled") -> BackupResult:
        """Take a consistent backup, rotate old archives, and upload to all configured sinks."""
        async with self._lock:
            now = datetime.now(UTC)
            ts_str = now.strftime("%Y%m%d_%H%M%SZ")

            archive_path = await asyncio.to_thread(
                _create_online_backup_sync,
                self.db_path,
                self.backup_dir,
                ts_str,
            )
            deleted = await asyncio.to_thread(
                _rotate_backups_sync,
                self.backup_dir,
                self.retention_days,
                now=now,
            )
            size_bytes = archive_path.stat().st_size

            caption = (
                f"Бэкап БД balans_bot ({reason})\n"
                f"Время (UTC): {now.strftime('%Y-%m-%d %H:%M:%S')}\n"
                f"Размер: {size_bytes / 1024:.1f} КБ"
            )

            sink_errors: list[str] = []
            for sink in self.sinks:
                try:
                    await sink.upload(archive_path, caption)
                except Exception as exc:
                    err_msg = f"{type(sink).__name__}: {exc}"
                    logger.exception("Backup sink upload failed (%s)", err_msg)
                    sink_errors.append(err_msg)

            logger.info(
                "Backup completed: %s (%d bytes, rotated=%d, sink_errors=%d)",
                archive_path.name,
                size_bytes,
                len(deleted),
                len(sink_errors),
            )
            return BackupResult(
                archive_path=archive_path,
                size_bytes=size_bytes,
                deleted_old_files=deleted,
                sink_errors=sink_errors,
            )


def seconds_until_next_utc_time(
    hour_utc: int,
    minute_utc: int,
    *,
    now: datetime | None = None,
) -> float:
    """Calculate seconds until the next occurrence of HH:MM UTC."""
    current = now or datetime.now(UTC)
    target = current.replace(hour=hour_utc, minute=minute_utc, second=0, microsecond=0)
    if target <= current:
        target += timedelta(days=1)
    return (target - current).total_seconds()


async def daily_backup_loop(
    service: BackupService,
    *,
    hour_utc: int = 3,
    minute_utc: int = 0,
) -> None:
    """Background task running a daily backup at the configured UTC time."""
    while True:
        delay = seconds_until_next_utc_time(hour_utc, minute_utc)
        logger.info("Next scheduled backup in %.0f seconds (%02d:%02d UTC)", delay, hour_utc, minute_utc)
        await asyncio.sleep(delay)
        try:
            await service.run_backup(reason="daily")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Scheduled backup failed")
            await asyncio.sleep(60)

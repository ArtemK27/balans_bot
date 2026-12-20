"""Async SQLite database layer with WAL, BEGIN IMMEDIATE, write lock, and SQL migrations."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite


def _split_sql_statements(sql_text: str) -> list[str]:
    """Split a migration SQL script into individual complete statements safely."""
    statements: list[str] = []
    buffer: list[str] = []

    for line in sql_text.splitlines():
        stripped = line.strip()
        if not buffer and (not stripped or stripped.startswith("--")):
            continue
        buffer.append(line)
        candidate = "\n".join(buffer)
        if sqlite3.complete_statement(candidate):
            stmt = candidate.strip()
            if stmt and stmt != ";":
                statements.append(stmt)
            buffer.clear()

    leftover = "\n".join(buffer).strip()
    if leftover and not all(
        ln.strip() == "" or ln.strip().startswith("--") for ln in buffer
    ):
        raise ValueError(f"Incomplete SQL statement in migration: {leftover[:120]!r}")

    return statements


class Database:
    """Single-process SQLite manager with separate read/write connections in WAL mode.

    - All write transactions run on a dedicated write connection serialized by
      `asyncio.Lock` and opened explicitly with `BEGIN IMMEDIATE`.
    - Read transactions run on a dedicated `query_only` read connection in WAL mode
      so multi-query reads see a consistent snapshot without dirty reads.
    """

    def __init__(self, db_path: Path, migrations_dir: Path) -> None:
        self.db_path = Path(db_path)
        self.migrations_dir = Path(migrations_dir)
        self._write_conn: aiosqlite.Connection | None = None
        self._read_conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()
        self._read_lock = asyncio.Lock()
        self._write_healthy = True
        self._read_healthy = True

    async def connect(self) -> None:
        """Open read/write connections, configure PRAGMAs, and apply pending migrations."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_healthy = True
        self._read_healthy = True

        try:
            write_conn = await aiosqlite.connect(
                self.db_path,
                isolation_level=None,  # explicit BEGIN IMMEDIATE / COMMIT / ROLLBACK
            )
            self._write_conn = write_conn
            write_conn.row_factory = aiosqlite.Row
            await write_conn.execute("PRAGMA journal_mode=WAL;")
            await write_conn.execute("PRAGMA foreign_keys=ON;")
            await write_conn.execute("PRAGMA busy_timeout=5000;")
            await write_conn.execute("PRAGMA synchronous=FULL;")

            read_conn = await aiosqlite.connect(
                self.db_path,
                isolation_level=None,
            )
            self._read_conn = read_conn
            read_conn.row_factory = aiosqlite.Row
            await read_conn.execute("PRAGMA foreign_keys=ON;")
            await read_conn.execute("PRAGMA busy_timeout=5000;")
            await read_conn.execute("PRAGMA query_only=ON;")

            await self.apply_migrations()
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        """Close read and write SQLite connections cleanly."""
        if self._read_conn is not None:
            try:
                await self._read_conn.close()
            finally:
                self._read_conn = None
        if self._write_conn is not None:
            try:
                await self._write_conn.close()
            finally:
                self._write_conn = None

    @staticmethod
    async def _force_rollback(conn: aiosqlite.Connection) -> bool:
        """Queue ROLLBACK on the aiosqlite worker thread and wait until settled.

        Because aiosqlite executes queued SQL on a background thread, a CancelledError
        during BEGIN or COMMIT may arrive before the worker finishes executing that
        statement. Queuing ROLLBACK unconditionally guarantees FIFO ordering after any
        pending BEGIN/COMMIT and leaves the connection outside any transaction.
        """
        rollback_task = asyncio.ensure_future(conn.execute("ROLLBACK"))
        while not rollback_task.done():
            try:
                await asyncio.shield(rollback_task)
            except asyncio.CancelledError:
                pass
            except (sqlite3.Error, RuntimeError):
                break

        if rollback_task.cancelled():
            return False

        exc = rollback_task.exception()
        if exc is not None:
            if (
                isinstance(exc, sqlite3.OperationalError)
                and "no transaction is active" in str(exc).lower()
            ):
                return not conn.in_transaction
            return False

        return not conn.in_transaction

    @asynccontextmanager
    async def write_transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Acquire the write lock and execute inside an explicit BEGIN IMMEDIATE transaction."""
        if self._write_conn is None:
            raise RuntimeError("Database is not connected")
        if not self._write_healthy:
            raise RuntimeError("Database write connection is in an unhealthy state")

        async with self._write_lock:
            conn = self._write_conn
            committed = False
            try:
                await conn.execute("BEGIN IMMEDIATE")
                yield conn
                if conn.in_transaction:
                    await conn.execute("COMMIT")
                committed = True
            except BaseException:
                if not committed:
                    ok = await self._force_rollback(conn)
                    if not ok:
                        self._write_healthy = False
                raise

    @asynccontextmanager
    async def read_transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Execute a consistent read-only WAL snapshot transaction."""
        if self._read_conn is None:
            raise RuntimeError("Database is not connected")
        if not self._read_healthy:
            raise RuntimeError("Database read connection is in an unhealthy state")

        async with self._read_lock:
            conn = self._read_conn
            try:
                await conn.execute("BEGIN DEFERRED")
                yield conn
            finally:
                ok = await self._force_rollback(conn)
                if not ok:
                    self._read_healthy = False

    async def health_check(self) -> bool:
        """Verify SQLite connectivity and healthy read/write connections."""
        if (
            self._read_conn is None
            or self._write_conn is None
            or not self._read_healthy
            or not self._write_healthy
        ):
            return False
        if self._write_conn.in_transaction and not self._write_lock.locked():
            self._write_healthy = False
            return False
        try:
            async with self.read_transaction() as conn:
                cursor = await conn.execute("SELECT 1")
                row = await cursor.fetchone()
                return row is not None and row[0] == 1
        except (sqlite3.Error, RuntimeError):
            return False

    async def apply_migrations(self) -> list[str]:
        """Atomically apply any unapplied *.sql files from migrations_dir in lexical order."""
        async with self.write_transaction() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    applied_at INTEGER NOT NULL
                )
                """
            )
            cursor = await conn.execute("SELECT version FROM schema_migrations")
            applied = {row["version"] for row in await cursor.fetchall()}

        if not self.migrations_dir.exists():
            return []

        migration_files = sorted(self.migrations_dir.glob("*.sql"))
        newly_applied: list[str] = []

        for path in migration_files:
            version = path.name
            if version in applied:
                continue

            sql_text = path.read_text(encoding="utf-8")
            statements = _split_sql_statements(sql_text)
            needs_fk_off = any(
                line.strip().lower() == "-- pragma: foreign_keys_off"
                for line in sql_text.splitlines()[:5]
            )

            if needs_fk_off:
                assert self._write_conn is not None
                await self._write_conn.execute("PRAGMA foreign_keys=OFF;")

            try:
                async with self.write_transaction() as conn:
                    for stmt in statements:
                        await conn.execute(stmt)
                    if needs_fk_off:
                        fk_cur = await conn.execute("PRAGMA foreign_key_check;")
                        fk_errors = await fk_cur.fetchall()
                        if fk_errors:
                            raise RuntimeError(
                                f"Foreign key check failed after migration {version}: {fk_errors}"
                            )
                    await conn.execute(
                        "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                        (version, int(time.time())),
                    )
            finally:
                if needs_fk_off and self._write_conn is not None:
                    await self._write_conn.execute("PRAGMA foreign_keys=ON;")
            newly_applied.append(version)

        return newly_applied

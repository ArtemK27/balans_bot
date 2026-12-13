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

    async def connect(self) -> None:
        """Open read/write connections, configure PRAGMAs, and apply pending migrations."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        write_conn = await aiosqlite.connect(
            self.db_path,
            isolation_level=None,  # explicit BEGIN IMMEDIATE / COMMIT / ROLLBACK
        )
        write_conn.row_factory = aiosqlite.Row
        await write_conn.execute("PRAGMA journal_mode=WAL;")
        await write_conn.execute("PRAGMA foreign_keys=ON;")
        await write_conn.execute("PRAGMA busy_timeout=5000;")
        await write_conn.execute("PRAGMA synchronous=NORMAL;")
        self._write_conn = write_conn

        read_conn = await aiosqlite.connect(
            self.db_path,
            isolation_level=None,
        )
        read_conn.row_factory = aiosqlite.Row
        await read_conn.execute("PRAGMA foreign_keys=ON;")
        await read_conn.execute("PRAGMA busy_timeout=5000;")
        await read_conn.execute("PRAGMA query_only=ON;")
        self._read_conn = read_conn

        await self.apply_migrations()

    async def close(self) -> None:
        """Close read and write SQLite connections cleanly."""
        if self._read_conn is not None:
            await self._read_conn.close()
            self._read_conn = None
        if self._write_conn is not None:
            await self._write_conn.close()
            self._write_conn = None

    @asynccontextmanager
    async def write_transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Acquire the write lock and execute inside an explicit BEGIN IMMEDIATE transaction."""
        if self._write_conn is None:
            raise RuntimeError("Database is not connected")

        async with self._write_lock:
            conn = self._write_conn
            await conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                if conn.in_transaction:
                    await conn.execute("ROLLBACK")
                raise
            else:
                if conn.in_transaction:
                    await conn.execute("COMMIT")

    @asynccontextmanager
    async def read_transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Execute a consistent read-only WAL snapshot transaction."""
        if self._read_conn is None:
            raise RuntimeError("Database is not connected")

        async with self._read_lock:
            conn = self._read_conn
            await conn.execute("BEGIN DEFERRED")
            try:
                yield conn
            finally:
                if conn.in_transaction:
                    await conn.execute("ROLLBACK")

    async def health_check(self) -> bool:
        """Verify SQLite connectivity with SELECT 1."""
        if self._read_conn is None:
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

            async with self.write_transaction() as conn:
                for stmt in statements:
                    await conn.execute(stmt)
                await conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, int(time.time())),
                )
            newly_applied.append(version)

        return newly_applied

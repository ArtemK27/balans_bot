"""Shared pytest fixtures for balans_bot tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.db import Database
from backend.repository import TripRepository

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = PROJECT_ROOT / "migrations"


@pytest.fixture
async def db(tmp_path: Path) -> Database:
    database = Database(
        db_path=tmp_path / "test_balans.db",
        migrations_dir=MIGRATIONS_DIR,
    )
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


@pytest.fixture
async def repo(db: Database) -> TripRepository:
    return TripRepository(db, default_timezone="Europe/Moscow")

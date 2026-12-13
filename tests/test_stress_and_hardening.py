"""Stress tests, fault-tolerance checks, and audit hardening regression tests (Stage 4)."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import hmac
import json
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

import httpx
import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageText,
    GetChatMember,
    SendMessage,
    SetMessageReaction,
    TelegramMethod,
)
from aiogram.types import (
    CallbackQuery,
    Chat,
    ChatMemberLeft,
    ChatMemberMember,
    ChatMemberOwner,
    ChatMemberRestricted,
    Message,
    Update,
    User,
)

from backend.backup import BackupService
from backend.bot.permissions import ChatPermissionChecker
from backend.bot.router import BotContext, build_router
from backend.calc import SplitMode
from backend.db import Database
from backend.main import create_app
from backend.repository import TripRepository
from backend.settings import Settings
from tests.conftest import MIGRATIONS_DIR

TEST_BOT_TOKEN = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"


def _build_init_data(*, user_id: int, first_name: str, bot_token: str = TEST_BOT_TOKEN) -> str:
    params = {
        "auth_date": str(int(time.time())),
        "user": json.dumps(
            {"id": user_id, "first_name": first_name, "username": f"u{user_id}"},
            separators=(",", ":"),
        ),
    }
    data_check_string = "\n".join(f"{k}={params[k]}" for k in sorted(params.keys()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    params["hash"] = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return urlencode(params)


class _HardeningFakeSession(BaseSession):
    def __init__(
        self,
        *,
        admins: set[int] | None = None,
        members: set[int] | None = None,
        restricted_in: set[int] | None = None,
        restricted_out: set[int] | None = None,
    ) -> None:
        super().__init__()
        self.admins: set[int] = set(admins or ())
        self.members: set[int] = set(members or ())
        self.restricted_in: set[int] = set(restricted_in or ())
        self.restricted_out: set[int] = set(restricted_out or ())
        self.sent_messages: list[SendMessage] = []
        self.callback_answers: list[AnswerCallbackQuery] = []

    async def close(self) -> None:
        return None

    async def stream_content(self, url: str, headers=None, timeout: int = 30, chunk_size: int = 65536, raise_for_status: bool = True):
        if False:
            yield b""

    async def make_request(self, bot: Bot, method: TelegramMethod, timeout: int | None = None):
        if isinstance(method, GetChatMember):
            u = User(id=method.user_id, is_bot=False, first_name=f"U{method.user_id}")
            if method.user_id in self.admins:
                return ChatMemberOwner(
                    status=ChatMemberStatus.CREATOR, user=u, is_anonymous=False
                )
            if method.user_id in self.members:
                return ChatMemberMember(status=ChatMemberStatus.MEMBER, user=u)
            if method.user_id in self.restricted_in:
                return ChatMemberRestricted.model_construct(
                    status=ChatMemberStatus.RESTRICTED,
                    user=u,
                    is_member=True,
                )
            if method.user_id in self.restricted_out:
                return ChatMemberRestricted.model_construct(
                    status=ChatMemberStatus.RESTRICTED,
                    user=u,
                    is_member=False,
                )
            return ChatMemberLeft(status=ChatMemberStatus.LEFT, user=u)

        if isinstance(method, SendMessage):
            self.sent_messages.append(method)
            return Message(
                message_id=100 + len(self.sent_messages),
                date=datetime.now(UTC),
                chat=Chat(id=int(method.chat_id), type=ChatType.SUPERGROUP, title="G"),
                text=method.text,
            )

        if isinstance(method, EditMessageText):
            chat_id = int(method.chat_id) if method.chat_id is not None else -1
            return Message(
                message_id=200,
                date=datetime.now(UTC),
                chat=Chat(id=chat_id, type=ChatType.SUPERGROUP, title="G"),
                text=method.text,
            )

        if isinstance(method, AnswerCallbackQuery):
            self.callback_answers.append(method)
            return True

        if isinstance(method, SetMessageReaction):
            return True

        return True


def _make_settings(tmp_path: Path, *, bot_token: str = TEST_BOT_TOKEN) -> Settings:
    return Settings(
        bot_token=bot_token,
        db_path=tmp_path / "stress.db",
        migrations_dir=MIGRATIONS_DIR,
        backup_dir=tmp_path / "backups",
        backup_chat_id=None,
        backup_retention_days=14,
        backup_hour_utc=3,
        backup_minute_utc=0,
        mini_app_short_name="balans_bot",
        mini_app_base_url="https://test.ak1976.duckdns.org",
        default_timezone="Europe/Moscow",
        log_level="INFO",
        host="127.0.0.1",
        port=8000,
    )


async def test_concurrent_wal_writes_and_reads_no_sqlite_busy(repo: TripRepository) -> None:
    """40 concurrent writers + 20 concurrent readers must never trigger SQLITE_BUSY or corrupt balances."""
    group = await repo.ensure_group(-100777, "Stress Group")
    trip = await repo.create_trip(
        group_id=group.id, name="Stress Trip", created_by_user_id=1, start_at=1_700_000_000
    )
    m1, _ = await repo.join_trip(
        trip_id=trip.id, user_id=1, display_name="A", persons_x100=200, start_at=1_700_000_000
    )
    m2, _ = await repo.join_trip(
        trip_id=trip.id, user_id=2, display_name="B", persons_x100=150, start_at=1_700_000_000
    )

    async def writer(i: int) -> None:
        payer = m1.id if i % 2 == 0 else m2.id
        await repo.create_expense(
            trip_id=trip.id,
            payer_member_id=payer,
            created_by_user_id=1 if i % 2 == 0 else 2,
            amount_kopecks=100_00 + i * 37,
            description=f"Item {i}",
            spent_at=1_700_000_100 + i,
            idempotency_key=f"stress-key-{i:04d}",
        )

    async def reader() -> None:
        for _ in range(5):
            _, calc = await repo.calculate_trip_by_id(trip.id)
            assert sum(b.balance_kopecks for b in calc.balances.values()) == 0
            await asyncio.sleep(0)

    await asyncio.gather(
        *(writer(i) for i in range(40)),
        *(reader() for _ in range(20)),
    )

    snapshot, calc = await repo.calculate_trip_by_id(trip.id)
    assert len(snapshot.expenses) == 40
    expected_total = sum(100_00 + i * 37 for i in range(40))
    assert calc.total_kopecks == expected_total
    assert sum(b.balance_kopecks for b in calc.balances.values()) == 0


async def test_transaction_cancellation_and_commit_failure_recover_cleanly(db: Database) -> None:
    """Cancelling mid-transaction or failing inside write_transaction must never wedge SQLite."""
    started = asyncio.Event()

    async def doomed_write() -> None:
        async with db.write_transaction() as conn:
            await conn.execute(
                "INSERT INTO groups (telegram_chat_id, title, default_timezone, created_at) VALUES (?, ?, ?, ?)",
                (-999001, "Cancelled", "UTC", 1_700_000_000),
            )
            started.set()
            await asyncio.sleep(60)

    task = asyncio.create_task(doomed_write())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert await db.health_check() is True

    # Next write succeeds cleanly and cancelled insert was rolled back.
    async with db.write_transaction() as conn:
        cur = await conn.execute("SELECT COUNT(*) FROM groups WHERE telegram_chat_id = ?", (-999001,))
        assert (await cur.fetchone())[0] == 0
        await conn.execute(
            "INSERT INTO groups (telegram_chat_id, title, default_timezone, created_at) VALUES (?, ?, ?, ?)",
            (-999002, "Alive", "UTC", 1_700_000_000),
        )

    assert await db.health_check() is True


async def test_callback_group_isolation_and_fsm_admin_recheck(repo: TripRepository, tmp_path: Path) -> None:
    """P0-1 & P2-1: Cross-group forged callbacks and revoked FSM admin are blocked."""
    session = _HardeningFakeSession(admins={100, 200}, members={100, 200})
    bot = Bot(token=TEST_BOT_TOKEN, session=session)
    dp = Dispatcher(storage=MemoryStorage())
    perms = ChatPermissionChecker(ttl_seconds=0.0)
    settings = _make_settings(tmp_path)
    dp.include_router(
        build_router(
            BotContext(repo=repo, settings=settings, permissions=perms, bot_username="testbot")
        )
    )

    try:
        g1 = await repo.ensure_group(-100111, "Group A")
        await repo.ensure_group(-100222, "Group B")
        trip_a = await repo.create_trip(
            group_id=g1.id, name="Trip A", created_by_user_id=100, start_at=1_700_000_000
        )
        await repo.join_trip(
            trip_id=trip_a.id, user_id=100, display_name="AdminA", persons_x100=200, start_at=1_700_000_000
        )

        # Forged callback sent in Group B trying to close Group A's trip!
        await dp.feed_update(
            bot,
            Update(
                update_id=1,
                callback_query=CallbackQuery(
                    id="forged_end",
                    from_user=User(id=200, is_bot=False, first_name="EvilAdmin"),
                    chat_instance="ci_b",
                    message=Message(
                        message_id=10,
                        date=datetime.now(UTC),
                        chat=Chat(id=-100222, type=ChatType.SUPERGROUP, title="Group B"),
                        text="end?",
                    ),
                    data=f"end_ok:{trip_a.id}:200",
                ),
            ),
        )
        still_active = await repo.get_trip(trip_a.id)
        assert still_active is not None and still_active.status == "active"

        # Forged join callback from Group B targeting Group A's trip!
        await dp.feed_update(
            bot,
            Update(
                update_id=2,
                callback_query=CallbackQuery(
                    id="forged_join",
                    from_user=User(id=200, is_bot=False, first_name="EvilAdmin"),
                    chat_instance="ci_b",
                    message=Message(
                        message_id=11,
                        date=datetime.now(UTC),
                        chat=Chat(id=-100222, type=ChatType.SUPERGROUP, title="Group B"),
                        text="join?",
                    ),
                    data=f"join_start:{trip_a.id}:200:100",
                ),
            ),
        )
        assert await repo.get_member_by_user_id(trip_a.id, 200) is None

        # P2-1: Admin starts /start FSM in Group B, then loses admin rights before sending name.
        await dp.feed_update(
            bot,
            Update(
                update_id=3,
                message=Message(
                    message_id=12,
                    date=datetime.now(UTC),
                    chat=Chat(id=-100222, type=ChatType.SUPERGROUP, title="Group B"),
                    from_user=User(id=200, is_bot=False, first_name="Demoted"),
                    text="/start",
                ),
            ),
        )
        session.admins.discard(200)
        await dp.feed_update(
            bot,
            Update(
                update_id=4,
                message=Message(
                    message_id=13,
                    date=datetime.now(UTC),
                    chat=Chat(id=-100222, type=ChatType.SUPERGROUP, title="Group B"),
                    from_user=User(id=200, is_bot=False, first_name="Demoted"),
                    text="Unauthorized Trip",
                ),
            ),
        )
        g2 = await repo.get_group_by_chat_id(-100222)
        assert g2 is not None
        assert await repo.get_active_trip(g2.id) is None
    finally:
        await bot.session.close()


async def test_migration_preserves_add_deduplication(repo: TripRepository) -> None:
    """P1-8: Same message_id in new supergroup after chat migration is NOT dropped as duplicate."""
    group = await repo.ensure_group(-5001, "Old Group")
    trip = await repo.create_trip(
        group_id=group.id, name="Migrated Trip", created_by_user_id=1, start_at=1_700_000_000
    )
    member, _ = await repo.join_trip(
        trip_id=trip.id, user_id=1, display_name="A", persons_x100=100, start_at=1_700_000_000
    )

    e1, c1 = await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=member.id,
        created_by_user_id=1,
        amount_kopecks=1000_00,
        description="Before migration",
        spent_at=1_700_000_100,
        source_chat_id=-5001,
        source_message_id=42,
    )
    assert c1 is True

    await repo.migrate_group_chat_id(-5001, -1009995001)

    # New message in supergroup happens to reuse message_id=42!
    e2, c2 = await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=member.id,
        created_by_user_id=1,
        amount_kopecks=2000_00,
        description="After migration",
        spent_at=1_700_000_200,
        source_chat_id=-1009995001,
        source_message_id=42,
    )
    assert c2 is True
    assert e2.id != e1.id

    # Genuine retry of the post-migration message IS deduplicated.
    e2_dup, c2_dup = await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=member.id,
        created_by_user_id=1,
        amount_kopecks=2000_00,
        description="After migration",
        spent_at=1_700_000_200,
        source_chat_id=-1009995001,
        source_message_id=42,
    )
    assert c2_dup is False
    assert e2_dup.id == e2.id


async def test_api_hardening_restricted_idempotency_conflicts_and_atomic_member(
    tmp_path: Path,
) -> None:
    """Tests P1-3, P1-4, P1-5, P1-6, P1-7, P2-6, P2-9 via real FastAPI REST API."""
    settings = _make_settings(tmp_path)
    app = create_app(settings=settings, start_bot=False, start_backup_scheduler=False)
    session = _HardeningFakeSession(
        admins={10},
        members={20},
        restricted_in={30},
        restricted_out={40},
    )
    fake_bot = Bot(token=TEST_BOT_TOKEN, session=session)

    async with app.router.lifespan_context(app):
        app.state.runtime.bot = fake_bot
        repo: TripRepository = app.state.runtime.repo
        group = await repo.ensure_group(-100888, "API Hardening Group")

        admin_hdr = {"X-Telegram-Init-Data": _build_init_data(user_id=10, first_name="Admin")}
        member_hdr = {"X-Telegram-Init-Data": _build_init_data(user_id=20, first_name="Member")}
        rest_in_hdr = {"X-Telegram-Init-Data": _build_init_data(user_id=30, first_name="RestIn")}
        rest_out_hdr = {"X-Telegram-Init-Data": _build_init_data(user_id=40, first_name="RestOut")}

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # P1-3: restricted with is_member=False -> 403; is_member=True -> 200
            r_out = await client.get(f"/api/groups/{group.id}/bootstrap", headers=rest_out_hdr)
            assert r_out.status_code == 403
            r_in = await client.get(f"/api/groups/{group.id}/bootstrap", headers=rest_in_hdr)
            assert r_in.status_code == 200

            # Create trip with HTML chars in name (P2-9)
            r_trip = await client.post(
                f"/api/groups/{group.id}/trips",
                headers=admin_hdr,
                json={"name": "Trip <A&B>", "timezone": "UTC"},
            )
            assert r_trip.status_code == 201
            trip_id = r_trip.json()["trip"]["id"]

            r_j1 = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/join",
                headers=admin_hdr,
                json={"persons_x100": 200, "start_mode": "trip_start"},
            )
            assert r_j1.status_code == 200
            r_j2 = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/join",
                headers=member_hdr,
                json={"persons_x100": 100, "start_mode": "trip_start"},
            )
            assert r_j2.status_code == 200
            members = r_j2.json()["members"]
            m_admin = next(m for m in members if m["user_id"] == 10)
            m_member = next(m for m in members if m["user_id"] == 20)

            # P1-4: Bounded active period [now-3600, now+3600) is active and allows early leave.
            now_ts = int(time.time())
            r_bounded = await client.patch(
                f"/api/groups/{group.id}/trips/{trip_id}/members/{m_member['id']}",
                headers=admin_hdr,
                json={
                    "periods": [
                        {
                            "persons_x100": 150,
                            "start_at": now_ts - 3600,
                            "end_at": now_ts + 3600,
                        }
                    ],
                    "expected_periods_version": m_member["periods_version"],
                },
            )
            assert r_bounded.status_code == 200
            m_member_v = next(
                m for m in r_bounded.json()["members"] if m["id"] == m_member["id"]
            )
            assert m_member_v["is_active"] is True
            assert m_member_v["current_persons_x100"] == 150
            stale_version = m_member_v["periods_version"]

            # P1-5: Member leaves early -> bumps periods_version; stale admin edit gets 409!
            r_leave = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/leave",
                headers=member_hdr,
            )
            assert r_leave.status_code == 200
            assert r_leave.json()["viewer_is_active"] is False

            r_stale_periods = await client.patch(
                f"/api/groups/{group.id}/trips/{trip_id}/members/{m_member['id']}",
                headers=admin_hdr,
                json={
                    "periods": [
                        {"persons_x100": 300, "start_at": now_ts - 3600, "end_at": None}
                    ],
                    "expected_periods_version": stale_version,
                },
            )
            assert r_stale_periods.status_code == 409

            # P1-7: Concurrent identical retries with same idempotency_key -> 1 expense & 1 notice.
            idem_key = "11111111-2222-4333-8444-555555555555"
            exp_body = {
                "payer_member_id": m_admin["id"],
                "amount_kopecks": 3000_00,
                "description": "Ужин",
                "spent_at": now_ts,
                "split_mode": "by_family_auto",
                "shares": [],
                "idempotency_key": idem_key,
            }
            msg_before = len(session.sent_messages)
            responses = await asyncio.gather(
                *(
                    client.post(
                        f"/api/groups/{group.id}/trips/{trip_id}/expenses",
                        headers=admin_hdr,
                        json=exp_body,
                    )
                    for _ in range(8)
                )
            )
            assert all(r.status_code == 201 for r in responses)
            assert len(responses[0].json()["expenses"]) == 1
            assert len(session.sent_messages) == msg_before + 1
            exp_id = responses[0].json()["expenses"][0]["id"]

            # Conflicting payload with same idempotency_key -> 409 Conflict!
            r_conflict_idem = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses",
                headers=admin_hdr,
                json={**exp_body, "amount_kopecks": 9999_00},
            )
            assert r_conflict_idem.status_code == 409

            # P1-6: Atomic member rename + invalid periods (orphaning expense) -> 422 AND name unchanged!
            r_atomic_fail = await client.patch(
                f"/api/groups/{group.id}/trips/{trip_id}/members/{m_admin['id']}",
                headers=admin_hdr,
                json={
                    "display_name": "Should Rollback <X>",
                    "periods": [],
                    "expected_periods_version": m_admin["periods_version"],
                },
            )
            assert r_atomic_fail.status_code == 422
            r_check = await client.get(
                f"/api/groups/{group.id}/trips/{trip_id}", headers=admin_hdr
            )
            refreshed_admin = next(
                m for m in r_check.json()["members"] if m["id"] == m_admin["id"]
            )
            assert refreshed_admin["display_name"] != "Should Rollback <X>"

            # Soft-delete expense, then retry create with same idempotency_key -> 409 Conflict!
            r_del = await client.delete(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses/{exp_id}",
                headers=admin_hdr,
                params={"expected_version": 1},
            )
            assert r_del.status_code == 200
            r_retry_deleted = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses",
                headers=admin_hdr,
                json=exp_body,
            )
            assert r_retry_deleted.status_code == 409

            # P2-6: Millisecond timestamp and huge weight rejected with 422.
            r_ms = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses",
                headers=admin_hdr,
                json={
                    **exp_body,
                    "spent_at": 1_700_000_000_000,
                    "idempotency_key": "22222222-2222-4333-8444-555555555555",
                },
            )
            assert r_ms.status_code == 422

            # P2-9: Rename with HTML characters escapes safely in Telegram notification.
            r_rename_html = await client.patch(
                f"/api/groups/{group.id}/trips/{trip_id}/members/{m_admin['id']}",
                headers=admin_hdr,
                json={"display_name": "Семья <A&B>"},
            )
            assert r_rename_html.status_code == 200
            assert "&lt;A&amp;B&gt;" in session.sent_messages[-1].text

    await fake_bot.session.close()


async def test_startup_fails_fast_without_bot_token_when_start_bot_true(tmp_path: Path) -> None:
    """P2-8: start_bot=True with empty BOT_TOKEN fails startup explicitly instead of /health 200."""
    settings = _make_settings(tmp_path, bot_token="")
    app = create_app(settings=settings, start_bot=True, start_backup_scheduler=False)
    with pytest.raises(RuntimeError, match="BOT_TOKEN"):
        async with app.router.lifespan_context(app):
            pass


async def test_backup_rejects_missing_db_and_full_restore_preserves_state(tmp_path: Path) -> None:
    """P2-10 & Recovery Drill: missing DB fails backup (no empty DB created); gunzip restore matches 100%."""
    missing_db = tmp_path / "does_not_exist.db"
    svc_missing = BackupService(db_path=missing_db, backup_dir=tmp_path / "b_missing")
    with pytest.raises(FileNotFoundError):
        await svc_missing.run_backup(reason="test")
    assert not missing_db.exists()

    # Populate live WAL DB, take backup, delete DB+-wal+-shm, restore strictly from .db.gz.
    db_path = tmp_path / "live.db"
    db = Database(db_path=db_path, migrations_dir=MIGRATIONS_DIR)
    await db.connect()
    repo = TripRepository(db)
    group = await repo.ensure_group(-100555, "Drill Group")
    trip = await repo.create_trip(
        group_id=group.id, name="Камчатка", created_by_user_id=1, start_at=1_700_000_000
    )
    m1, _ = await repo.join_trip(
        trip_id=trip.id, user_id=1, display_name="Ивановы", persons_x100=250, start_at=1_700_000_000
    )
    _m2, _ = await repo.join_trip(
        trip_id=trip.id, user_id=2, display_name="Петровы", persons_x100=150, start_at=1_700_000_000
    )
    await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=m1.id,
        created_by_user_id=1,
        amount_kopecks=8000_00,
        description="Вертолёт",
        spent_at=1_700_000_500,
        split_mode=SplitMode.BY_FAMILY_AUTO,
        receipt_photo_file_id="AgACAgIAAxkBAAIB_drill_photo",
        source_chat_id=-100555,
        source_message_id=77,
    )
    snap_before, calc_before = await repo.calculate_trip_by_id(trip.id)

    svc = BackupService(db_path=db_path, backup_dir=tmp_path / "backups")
    res = await svc.run_backup(reason="drill")
    await db.close()

    # Wipe live DB including -wal and -shm.
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)
    assert not db_path.exists()

    # Restore strictly from .db.gz.
    with gzip.open(res.archive_path, "rb") as f_in, db_path.open("wb") as f_out:
        shutil.copyfileobj(f_in, f_out)

    db_restored = Database(db_path=db_path, migrations_dir=MIGRATIONS_DIR)
    await db_restored.connect()
    try:
        repo_restored = TripRepository(db_restored)
        snap_after, calc_after = await repo_restored.calculate_trip_by_id(trip.id)
        assert snap_after.trip == snap_before.trip
        assert snap_after.members == snap_before.members
        assert snap_after.expenses == snap_before.expenses
        assert snap_after.expenses[0].receipt_photo_file_id == "AgACAgIAAxkBAAIB_drill_photo"
        assert calc_after == calc_before
    finally:
        await db_restored.close()

"""Tests for Feature A (needs_review) and Feature B (one-time silent inactivity reminders)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramNetworkError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import (
    SendMessage,
    SetMessageReaction,
    TelegramMethod,
)
from aiogram.types import (
    CallbackQuery,
    Chat,
    Message,
    Update,
    User,
)

from backend.api.notify import reset_notification_batches
from backend.bot.permissions import ChatPermissionChecker
from backend.bot.router import (
    BotContext,
    _parse_description_review,
    _truncate_preview,
    build_router,
)
from backend.db import Database
from backend.inactivity import check_and_send_inactivity_reminders
from backend.main import create_app
from backend.repository import ConflictError, TripRepository
from backend.settings import Settings
from tests.conftest import MIGRATIONS_DIR
from tests.test_api import TEST_BOT_TOKEN, _ApiFakeSession, _build_init_data
from tests.test_api import _make_settings as _make_api_settings
from tests.test_bot_and_health import _FakeSession, _make_group_message, _make_settings


def test_parse_description_review_helper() -> None:
    assert _parse_description_review("алкоголь на Артёма и Лёшу ?") == (
        "алкоголь на Артёма и Лёшу",
        True,
    )
    assert _parse_description_review("рыба?") == ("рыба", True)
    assert _parse_description_review("рыба???") == ("рыба", True)
    assert _parse_description_review("?") == ("?", True)
    assert _parse_description_review("продукты") == ("продукты", False)
    assert _parse_description_review("кто? рыба") == ("кто? рыба", False)


def test_settings_inactivity_days_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INACTIVITY_REMINDER_DAYS", "0")
    assert Settings.from_env().inactivity_reminder_days == 0

    monkeypatch.setenv("INACTIVITY_REMINDER_DAYS", "10")
    assert Settings.from_env().inactivity_reminder_days == 10

    monkeypatch.setenv("INACTIVITY_REMINDER_DAYS", "-1")
    with pytest.raises(ValueError, match="INACTIVITY_REMINDER_DAYS"):
        Settings.from_env()

    monkeypatch.setenv("INACTIVITY_REMINDER_DAYS", "400")
    with pytest.raises(ValueError, match="INACTIVITY_REMINDER_DAYS"):
        Settings.from_env()


async def test_migration_003_upgrades_existing_002_database(tmp_path: Path) -> None:
    """Verify migration 003 applies cleanly on a DB that already has 001 + 002 data."""
    db_path = tmp_path / "legacy_v2.db"
    partial_migrations = tmp_path / "migrations_002"
    partial_migrations.mkdir()
    for name in ("001_init.sql", "002_hardening.sql"):
        (partial_migrations / name).write_text(
            (MIGRATIONS_DIR / name).read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    db_old = Database(db_path=db_path, migrations_dir=partial_migrations)
    await db_old.connect()
    async with db_old.write_transaction() as conn:
        now = 1_700_000_000
        await conn.execute(
            "INSERT INTO groups (telegram_chat_id, title, default_timezone, created_at) VALUES (-1001, 'G', 'UTC', ?)",
            (now,),
        )
        await conn.execute(
            "INSERT INTO trips (group_id, name, status, timezone, created_by_user_id, start_at, end_at) VALUES (1, 'T', 'active', 'UTC', 10, ?, NULL)",
            (now,),
        )
        await conn.execute(
            "INSERT INTO trip_members (trip_id, user_id, display_name, created_at) VALUES (1, 10, 'A', ?)",
            (now,),
        )
        await conn.execute(
            "INSERT INTO member_periods (trip_member_id, persons_x100, start_at, end_at) VALUES (1, 100, ?, NULL)",
            (now,),
        )
        await conn.execute(
            """
            INSERT INTO expenses (
                trip_id, payer_member_id, created_by_user_id, amount_kopecks,
                description, spent_at, split_mode, version,
                idempotency_key, idempotency_fingerprint, created_at, updated_at
            ) VALUES (1, 1, 10, 10000, 'старая трата', ?, 'by_family_auto', 1, 'legacy-idem-key-1', ?, ?, ?)
            """,
            (
                now,
                # Exact pre-003 canonical SHA-256 without needs_review key
                __import__("hashlib")
                .sha256(
                    __import__("json")
                    .dumps(
                        {
                            "amount_kopecks": 10000,
                            "created_by_user_id": 10,
                            "description": "старая трата",
                            "payer_member_id": 1,
                            "shares": [],
                            "spent_at": now,
                            "split_mode": "by_family_auto",
                        },
                        separators=(",", ":"),
                        sort_keys=True,
                    )
                    .encode("utf-8")
                )
                .hexdigest(),
                now,
                now,
            ),
        )
    await db_old.close()

    # Now open with full migrations including 003.
    db_new = Database(db_path=db_path, migrations_dir=MIGRATIONS_DIR)
    await db_new.connect()
    try:
        repo = TripRepository(db_new, default_timezone="UTC")
        snap = await repo.get_trip_snapshot(1)
        assert snap.trip.inactivity_reminder_days == 5
        assert snap.trip.inactivity_reminded_at is None
        assert len(snap.expenses) == 1
        assert snap.expenses[0].needs_review is False

        # Retrying pre-003 idempotency key with needs_review=False must deduplicate (no 409/duplicate)
        existing, created = await repo.create_expense(
            trip_id=1,
            payer_member_id=1,
            created_by_user_id=10,
            amount_kopecks=10000,
            description="старая трата",
            spent_at=now,
            idempotency_key="legacy-idem-key-1",
            needs_review=False,
        )
        assert created is False
        assert existing.id == snap.expenses[0].id
    finally:
        await db_new.close()


async def test_bot_add_question_mark_sets_needs_review_and_eyes_reaction(
    db: Database,
    repo: TripRepository,
    tmp_path: Path,
) -> None:
    session = _FakeSession(admin_ids={100})
    bot = Bot(token="123456:TESTTOKEN", session=session)
    dp = Dispatcher(storage=MemoryStorage())
    ctx = BotContext(
        repo=repo,
        settings=_make_settings(tmp_path),
        permissions=ChatPermissionChecker(ttl_seconds=60.0),
        bot_username="balans_test_bot",
    )
    dp.include_router(build_router(ctx))

    upd_id = 1

    async def send(msg: Message) -> None:
        nonlocal upd_id
        await dp.feed_update(bot, Update(update_id=upd_id, message=msg))
        upd_id += 1

    await send(_make_group_message(message_id=1, user_id=100, text="/start Поход"))
    await send(_make_group_message(message_id=2, user_id=100, text="/join 2"))

    # Regular expense -> 👍, needs_review = False
    await send(_make_group_message(message_id=3, user_id=100, text="/a 1000 хлеб"))
    # Review expense with Cyrillic /а and spaced '?' -> 👀, needs_review = True
    await send(
        _make_group_message(
            message_id=4,
            user_id=100,
            text="/а 3200 алкоголь на Артёма и Лёшу ?",
        )
    )
    # Review expense with attached '?' -> 👀, needs_review = True
    await send(_make_group_message(message_id=5, user_id=100, text="/a 1800 рыба?"))

    group = await repo.get_group_by_chat_id(-100500)
    assert group is not None
    trip = await repo.get_active_trip(group.id)
    assert trip is not None
    snap = await repo.get_trip_snapshot(trip.id)
    assert len(snap.expenses) == 3

    by_desc = {e.description: e for e in snap.expenses}
    assert by_desc["хлеб"].needs_review is False
    assert by_desc["алкоголь на Артёма и Лёшу"].needs_review is True
    assert by_desc["рыба"].needs_review is True

    reactions = [c for c in session.calls if isinstance(c, SetMessageReaction)]
    assert len(reactions) == 3
    assert reactions[0].reaction[0].emoji == "👍"
    assert reactions[1].reaction[0].emoji == "👀"
    assert reactions[2].reaction[0].emoji == "👀"

    # /status mentions review count
    session.calls.clear()
    await send(_make_group_message(message_id=6, user_id=100, text="/status"))
    status_msgs = [c for c in session.calls if isinstance(c, SendMessage)]
    assert any("Требуют уточнения: <b>2</b>" in m.text for m in status_msgs)

    # /end warns admin about 2 unreviewed expenses and offers Mini App + force-close
    session.calls.clear()
    await send(_make_group_message(message_id=7, user_id=100, text="/end"))
    end_msgs = [c for c in session.calls if isinstance(c, SendMessage)]
    assert len(end_msgs) == 1
    end_msg = end_msgs[0]
    assert "Трат с пометкой «Уточнить»: 2" in end_msg.text
    assert "алкоголь на Артёма и Лёшу" in end_msg.text
    assert "рыба" in end_msg.text
    kb_rows = end_msg.reply_markup.inline_keyboard
    assert len(kb_rows) == 2
    assert kb_rows[0][0].text == "Разобрать в Mini App"
    assert "startapp=g_" in (kb_rows[0][0].url or "")
    assert kb_rows[1][0].text == "Всё равно завершить"
    assert kb_rows[1][0].callback_data == f"end_force:{trip.id}:100"

    # Stale end_ok button MUST NOT close trip while needs_review expenses exist
    stale_cb = CallbackQuery(
        id="cb_end_stale",
        from_user=User(id=100, is_bot=False, first_name="Алексей"),
        chat_instance="inst",
        message=_make_group_message(message_id=998, user_id=100, text="stale confirm"),
        data=f"end_ok:{trip.id}:100",
    )
    await dp.feed_update(bot, Update(update_id=upd_id, callback_query=stale_cb))
    upd_id += 1
    still_active = await repo.get_trip(trip.id)
    assert still_active is not None
    assert still_active.status == "active"

    # Confirming force-close via end_force closes the trip
    cb = CallbackQuery(
        id="cb_end_force",
        from_user=User(id=100, is_bot=False, first_name="Алексей"),
        chat_instance="inst",
        message=_make_group_message(message_id=999, user_id=100, text="confirm"),
        data=f"end_force:{trip.id}:100",
    )
    await dp.feed_update(bot, Update(update_id=upd_id, callback_query=cb))
    closed = await repo.get_trip(trip.id)
    assert closed is not None
    assert closed.status == "closed"


def test_end_preview_truncates_long_descriptions() -> None:
    long_text = "очень длинное описание " * 40
    truncated = _truncate_preview(long_text)
    assert len(truncated) <= 120
    assert truncated.endswith("…")


async def test_api_needs_review_idempotency_and_inactivity_setting(tmp_path: Path) -> None:
    reset_notification_batches()
    settings = _make_api_settings(tmp_path)
    app = create_app(
        settings=settings,
        start_bot=False,
        start_backup_scheduler=False,
        start_inactivity_scheduler=False,
    )
    session = _ApiFakeSession(admins={10}, members={10, 20})
    fake_bot = Bot(token=TEST_BOT_TOKEN, session=session)

    admin_hdr = {"X-Telegram-Init-Data": _build_init_data(user_id=10, first_name="Админ")}
    member_hdr = {"X-Telegram-Init-Data": _build_init_data(user_id=20, first_name="Участник")}

    async with app.router.lifespan_context(app):
        app.state.runtime.bot = fake_bot
        group = await app.state.runtime.repo.ensure_group(-100888, "API Group")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            r = await client.post(
                f"/api/groups/{group.id}/trips",
                headers=admin_hdr,
                json={"name": "Алтай"},
            )
            assert r.status_code == 201
            trip_data = r.json()["trip"]
            trip_id = trip_data["id"]
            assert trip_data["inactivity_reminder_days"] == 5

            # Join member
            r = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/join",
                headers=member_hdr,
                json={"persons_x100": 200},
            )
            assert r.status_code == 200
            member_id = r.json()["members"][0]["id"]

            # Create expense with needs_review=True
            r = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses",
                headers=member_hdr,
                json={
                    "payer_member_id": member_id,
                    "amount_kopecks": 150_000,
                    "description": "алкоголь",
                    "idempotency_key": "review-key-0001",
                    "needs_review": True,
                },
            )
            assert r.status_code == 201
            exp = r.json()["expenses"][0]
            assert exp["needs_review"] is True

            # Same idempotency key with different needs_review -> 409 Conflict
            r = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses",
                headers=member_hdr,
                json={
                    "payer_member_id": member_id,
                    "amount_kopecks": 150_000,
                    "description": "алкоголь",
                    "idempotency_key": "review-key-0001",
                    "needs_review": False,
                },
            )
            assert r.status_code == 409

            # Clear needs_review via PATCH
            r = await client.patch(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses/{exp['id']}",
                headers=member_hdr,
                json={
                    "expected_version": exp["version"],
                    "payer_member_id": member_id,
                    "amount_kopecks": 150_000,
                    "description": "алкоголь",
                    "spent_at": exp["spent_at"],
                    "split_mode": "by_family_auto",
                    "shares": [],
                    "needs_review": False,
                },
            )
            assert r.status_code == 200
            assert r.json()["expenses"][0]["needs_review"] is False

            # Member cannot update trip inactivity setting
            r = await client.patch(
                f"/api/groups/{group.id}/trips/{trip_id}",
                headers=member_hdr,
                json={"inactivity_reminder_days": 7},
            )
            assert r.status_code == 403

            # Admin updates inactivity_reminder_days to 7, then 0 (disabled)
            r = await client.patch(
                f"/api/groups/{group.id}/trips/{trip_id}",
                headers=admin_hdr,
                json={"inactivity_reminder_days": 7},
            )
            assert r.status_code == 200
            assert r.json()["trip"]["inactivity_reminder_days"] == 7

            r = await client.patch(
                f"/api/groups/{group.id}/trips/{trip_id}",
                headers=admin_hdr,
                json={"inactivity_reminder_days": 0},
            )
            assert r.status_code == 200
            assert r.json()["trip"]["inactivity_reminder_days"] == 0

            # Invalid value rejected by validation
            r = await client.patch(
                f"/api/groups/{group.id}/trips/{trip_id}",
                headers=admin_hdr,
                json={"inactivity_reminder_days": 400},
            )
            assert r.status_code == 422

            # Close protection: flag expense again -> non-force close returns 409, force=true closes
            r = await client.patch(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses/{exp['id']}",
                headers=member_hdr,
                json={
                    "expected_version": exp["version"] + 1,
                    "payer_member_id": member_id,
                    "amount_kopecks": 150_000,
                    "description": "алкоголь",
                    "spent_at": exp["spent_at"],
                    "split_mode": "by_family_auto",
                    "shares": [],
                    "needs_review": True,
                },
            )
            assert r.status_code == 200

            r = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/close",
                headers=admin_hdr,
            )
            assert r.status_code == 409

            r = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/close?force=true",
                headers=admin_hdr,
            )
            assert r.status_code == 200
            assert r.json()["trip"]["status"] == "closed"

            # Member cannot reopen a closed trip
            r = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/reopen",
                headers=member_hdr,
            )
            assert r.status_code == 403

            # Admin can reopen closed trip when no other trip is active
            r = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/reopen",
                headers=admin_hdr,
            )
            assert r.status_code == 200
            reopened_data = r.json()["trip"]
            assert reopened_data["status"] == "active"
            assert reopened_data["end_at"] is None
            assert any(
                "вернул(а) поездку" in m.text and m.disable_notification is False
                for m in session.sent_messages
            )

            # Reopening an already-active trip returns 409
            r = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/reopen",
                headers=admin_hdr,
            )
            assert r.status_code == 409

            # Close trip 1, start trip 2, then trying to reopen trip 1 returns 409
            r = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/close?force=true",
                headers=admin_hdr,
            )
            assert r.status_code == 200

            r = await client.post(
                f"/api/groups/{group.id}/trips",
                headers=admin_hdr,
                json={"name": "Камчатка"},
            )
            assert r.status_code == 201

            r = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/reopen",
                headers=admin_hdr,
            )
            assert r.status_code == 409


class _ReminderFakeSession(BaseSession):
    def __init__(self, *, fail_send: bool = False) -> None:
        super().__init__()
        self.fail_send = fail_send
        self.sent: list[SendMessage] = []

    async def close(self) -> None:
        return None

    async def stream_content(self, url: str, headers=None, timeout: int = 30, chunk_size: int = 65536, raise_for_status: bool = True):
        if False:
            yield b""

    async def make_request(self, bot: Bot, method: TelegramMethod, timeout: int | None = None):
        if isinstance(method, SendMessage):
            if self.fail_send:
                raise TelegramNetworkError(method=method, message="Timeout")
            self.sent.append(method)
            return Message(
                message_id=500 + len(self.sent),
                date=datetime.now(UTC),
                chat=Chat(id=int(method.chat_id), type=ChatType.SUPERGROUP, title="G"),
                text=method.text,
            )
        return True


async def test_inactivity_reminder_lifecycle_one_shot_reset_and_disabled(
    db: Database,
    repo: TripRepository,
) -> None:
    reset_notification_batches()
    group = await repo.ensure_group(-100999, "Idle Group")
    t0 = 1_700_000_000
    trip = await repo.create_trip(
        group_id=group.id,
        name="Карелия",
        created_by_user_id=10,
        start_at=t0,
        inactivity_reminder_days=5,
    )
    member, _ = await repo.join_trip(
        trip_id=trip.id,
        user_id=10,
        display_name="Артём",
        persons_x100=200,
        start_at=t0,
    )
    # Add an expense at t0 + 1 day with needs_review=True (simulate old created_at)
    exp, _ = await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=member.id,
        created_by_user_id=10,
        amount_kopecks=200_000,
        description="лодка",
        spent_at=t0 + 86_400,
        needs_review=True,
    )
    async with db.write_transaction() as conn:
        await conn.execute(
            "UPDATE expenses SET created_at = ? WHERE id = ?",
            (t0 + 86_400, exp.id),
        )

    session = _ReminderFakeSession()
    bot = Bot(token=TEST_BOT_TOKEN, session=session)

    # 4 days after last expense -> NOT due yet
    sent = await check_and_send_inactivity_reminders(
        repo,
        bot,
        bot_username="balans_bot",
        mini_app_short_name="app",
        now_ts=t0 + 5 * 86_400 - 1,
    )
    assert sent == 0
    assert len(session.sent) == 0

    # Exactly 5 days after last expense -> fires ONCE silently, mentions 1 unreviewed
    remind_ts = t0 + 6 * 86_400
    sent = await check_and_send_inactivity_reminders(
        repo,
        bot,
        bot_username="balans_bot",
        mini_app_short_name="app",
        now_ts=remind_ts,
    )
    assert sent == 1
    assert len(session.sent) == 1
    msg = session.sent[0]
    assert msg.disable_notification is True
    assert "Карелия" in msg.text
    assert "5 дней" in msg.text
    assert "Трат с пометкой «Уточнить»: <b>1</b>" in msg.text
    assert msg.reply_markup is not None
    assert "startapp=g_" in (msg.reply_markup.inline_keyboard[0][0].url or "")

    updated_trip = await repo.get_trip(trip.id)
    assert updated_trip is not None
    assert updated_trip.inactivity_reminded_at == remind_ts

    # Next day -> does NOT repeat (already reminded)
    sent_again = await check_and_send_inactivity_reminders(
        repo,
        bot,
        bot_username="balans_bot",
        mini_app_short_name="app",
        now_ts=remind_ts + 86_400,
    )
    assert sent_again == 0
    assert len(session.sent) == 1

    # Adding a new expense resets inactivity_reminded_at to NULL
    new_exp, _ = await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=member.id,
        created_by_user_id=10,
        amount_kopecks=50_000,
        description="бензин",
        spent_at=remind_ts + 86_400,
        needs_review=False,
    )
    refreshed = await repo.get_trip(trip.id)
    assert refreshed is not None
    assert refreshed.inactivity_reminded_at is None

    # Set created_at of new_exp to remind_ts + 1 day, then verify reminder fires again after 5 more days
    new_activity_ts = remind_ts + 86_400
    async with db.write_transaction() as conn:
        await conn.execute(
            "UPDATE expenses SET created_at = ? WHERE id = ?",
            (new_activity_ts, new_exp.id),
        )

    assert (
        await check_and_send_inactivity_reminders(
            repo,
            bot,
            bot_username="balans_bot",
            mini_app_short_name="app",
            now_ts=new_activity_ts + 4 * 86_400,
        )
        == 0
    )
    assert (
        await check_and_send_inactivity_reminders(
            repo,
            bot,
            bot_username="balans_bot",
            mini_app_short_name="app",
            now_ts=new_activity_ts + 5 * 86_400,
        )
        == 1
    )
    assert len(session.sent) == 2

    # Updating inactivity_reminder_days resets inactivity_reminded_at; 0 disables it
    t_off = await repo.update_trip(trip.id, inactivity_reminder_days=0)
    assert t_off.inactivity_reminder_days == 0
    assert t_off.inactivity_reminded_at is None
    assert (
        await check_and_send_inactivity_reminders(
            repo,
            bot,
            bot_username="balans_bot",
            mini_app_short_name="app",
            now_ts=new_activity_ts + 30 * 86_400,
        )
        == 0
    )


async def test_inactivity_reminder_skips_closed_trips_and_handles_telegram_error(
    db: Database,
    repo: TripRepository,
) -> None:
    group1 = await repo.ensure_group(-101001, "Closed Group")
    group2 = await repo.ensure_group(-101002, "Error Group")
    t0 = 1_700_000_000

    closed_trip = await repo.create_trip(
        group_id=group1.id,
        name="Закрытая",
        created_by_user_id=1,
        start_at=t0,
        inactivity_reminder_days=3,
    )
    await repo.close_trip(closed_trip.id, end_at=t0 + 3600)

    active_trip = await repo.create_trip(
        group_id=group2.id,
        name="Активная",
        created_by_user_id=1,
        start_at=t0,
        inactivity_reminder_days=3,
    )

    # Simulate Telegram network error -> does not crash, still marks claimed atomically
    failing_session = _ReminderFakeSession(fail_send=True)
    failing_bot = Bot(token=TEST_BOT_TOKEN, session=failing_session)
    sent = await check_and_send_inactivity_reminders(
        repo,
        failing_bot,
        now_ts=t0 + 4 * 86_400,
    )
    assert sent == 0
    t_after = await repo.get_trip(active_trip.id)
    assert t_after is not None
    assert t_after.inactivity_reminded_at == t0 + 4 * 86_400
    t_closed = await repo.get_trip(closed_trip.id)
    assert t_closed is not None
    assert t_closed.inactivity_reminded_at is None


async def test_soft_deleted_new_expense_does_not_retrigger_reminder_immediately(
    db: Database,
    repo: TripRepository,
) -> None:
    group = await repo.ensure_group(-101003, "Soft Delete Group")
    t0 = 1_700_000_000
    trip = await repo.create_trip(
        group_id=group.id,
        name="Байкал",
        created_by_user_id=1,
        start_at=t0,
        inactivity_reminder_days=5,
    )
    member, _ = await repo.join_trip(
        trip_id=trip.id,
        user_id=1,
        display_name="Артём",
        persons_x100=200,
        start_at=t0,
    )
    session = _ReminderFakeSession()
    bot = Bot(token=TEST_BOT_TOKEN, session=session)

    # First reminder fires at t0 + 5 days
    remind_ts = t0 + 5 * 86_400
    assert await check_and_send_inactivity_reminders(repo, bot, now_ts=remind_ts) == 1

    # User adds an expense by mistake at remind_ts + 1h and immediately soft-deletes it
    mistake_ts = remind_ts + 3600
    exp, _ = await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=member.id,
        created_by_user_id=1,
        amount_kopecks=10_000,
        description="ошибка",
        spent_at=mistake_ts,
    )
    async with db.write_transaction() as conn:
        await conn.execute(
            "UPDATE expenses SET created_at = ? WHERE id = ?",
            (mistake_ts, exp.id),
        )
    await repo.soft_delete_expense(
        trip_id=trip.id,
        expense_id=exp.id,
        deleted_by_user_id=1,
    )

    # Next hourly check MUST NOT fire another reminder immediately
    assert (
        await check_and_send_inactivity_reminders(repo, bot, now_ts=mistake_ts + 3600)
        == 0
    )

    # Verify close_trip without force raises ConflictError when flagged expense exists
    await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=member.id,
        created_by_user_id=1,
        amount_kopecks=10_000,
        description="рыба",
        spent_at=mistake_ts + 7200,
        needs_review=True,
    )
    with pytest.raises(ConflictError):
        await repo.close_trip(trip.id, force=False)
    closed = await repo.close_trip(trip.id, force=True)
    assert closed.status == "closed"

    # Reopening an old closed trip must not immediately trigger a stale inactivity reminder
    reopened = await repo.reopen_trip(trip.id)
    assert reopened.status == "active"
    assert reopened.end_at is None
    assert reopened.inactivity_reminded_at is not None
    assert (
        await check_and_send_inactivity_reminders(
            repo, bot, now_ts=mistake_ts + 30 * 86_400
        )
        == 0
    )

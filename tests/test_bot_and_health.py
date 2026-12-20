"""Tests for aiogram 3 bot router handlers and FastAPI /health endpoint."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import httpx
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.exceptions import TelegramNetworkError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageText,
    GetChatMember,
    SendDocument,
    SendMessage,
    SetMessageReaction,
    TelegramMethod,
)
from aiogram.types import (
    CallbackQuery,
    Chat,
    ChatMemberMember,
    ChatMemberOwner,
    Message,
    PhotoSize,
    Update,
    User,
)

from backend.backup import BackupService, TelegramBackupSink
from backend.bot.permissions import ChatPermissionChecker
from backend.bot.router import (
    BotContext,
    _match_add_command,
    build_router,
    setup_bot_commands,
)
from backend.db import Database
from backend.main import create_app
from backend.repository import TripRepository
from backend.settings import Settings
from tests.conftest import MIGRATIONS_DIR


def _make_settings(tmp_path: Path, *, bot_token: str = "") -> Settings:
    return Settings(
        bot_token=bot_token,
        db_path=tmp_path / "app.db",
        migrations_dir=MIGRATIONS_DIR,
        backup_dir=tmp_path / "backups",
        backup_chat_id=999,
        backup_retention_days=14,
        backup_hour_utc=3,
        backup_minute_utc=0,
        mini_app_short_name="app",
        mini_app_base_url="https://test.ak1976.duckdns.org",
        default_timezone="Europe/Moscow",
        log_level="INFO",
        host="127.0.0.1",
        port=8000,
    )


class _FakeSession(BaseSession):
    """In-memory aiogram session capturing every outgoing Telegram API call."""

    def __init__(self, *, admin_ids: set[int], fail_reaction: bool = False) -> None:
        super().__init__()
        self.admin_ids = admin_ids
        self.fail_reaction = fail_reaction
        self.calls: list[TelegramMethod] = []

    async def close(self) -> None:
        return None

    async def stream_content(self, url: str, headers=None, timeout: int = 30, chunk_size: int = 65536, raise_for_status: bool = True):
        if False:
            yield b""

    async def make_request(self, bot: Bot, method: TelegramMethod, timeout: int | None = None):
        self.calls.append(method)

        if isinstance(method, GetChatMember):
            user = User(id=method.user_id, is_bot=False, first_name=f"U{method.user_id}")
            if method.user_id in self.admin_ids:
                return ChatMemberOwner(
                    status=ChatMemberStatus.CREATOR,
                    user=user,
                    is_anonymous=False,
                )
            return ChatMemberMember(status=ChatMemberStatus.MEMBER, user=user)

        if isinstance(method, SetMessageReaction):
            if self.fail_reaction:
                raise TelegramNetworkError(method=method, message="Network down")
            return True

        if isinstance(method, (SendMessage, EditMessageText, SendDocument)):
            chat_id = method.chat_id if isinstance(method.chat_id, int) else -1
            return Message(
                message_id=900 + len(self.calls),
                date=datetime.now(UTC),
                chat=Chat(id=chat_id, type=ChatType.SUPERGROUP, title="Test"),
                text=getattr(method, "text", None),
            )

        if isinstance(method, AnswerCallbackQuery):
            return True

        return True


def _make_group_message(
    *,
    message_id: int,
    chat_id: int = -100500,
    user_id: int = 100,
    first_name: str = "Алексей",
    text: str | None = None,
    caption: str | None = None,
    photo_file_id: str | None = None,
    migrate_to_chat_id: int | None = None,
) -> Message:
    photos = (
        [
            PhotoSize(
                file_id=photo_file_id,
                file_unique_id="uniq_" + photo_file_id,
                width=800,
                height=600,
            )
        ]
        if photo_file_id
        else None
    )
    return Message(
        message_id=message_id,
        date=datetime.now(UTC),
        chat=Chat(id=chat_id, type=ChatType.SUPERGROUP, title="Поездка Чат"),
        from_user=User(id=user_id, is_bot=False, first_name=first_name),
        text=text,
        caption=caption,
        photo=photos,
        migrate_to_chat_id=migrate_to_chat_id,
    )


def test_add_command_regex_latin_and_cyrillic() -> None:
    assert _match_add_command("/a 5664 продукты", "balans_test_bot") is not None
    assert _match_add_command("/а 1200+350 шашлык", "balans_test_bot") is not None
    assert _match_add_command("/A@balans_test_bot 100 вода", "balans_test_bot") is not None
    assert _match_add_command("/a@other_bot 100 вода", "balans_test_bot") is None
    assert _match_add_command("просто текст", "balans_test_bot") is None


async def test_bot_end_to_end_trip_flow_and_reaction_resilience(
    db: Database,
    repo: TripRepository,
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    session = _FakeSession(admin_ids={100}, fail_reaction=True)
    bot = Bot(token="123456:TESTTOKEN", session=session)

    backup_service = BackupService(
        db_path=db.db_path,
        backup_dir=tmp_path / "backups",
        retention_days=14,
        sinks=[TelegramBackupSink(bot=bot, chat_id=999)],
    )
    ctx = BotContext(
        repo=repo,
        settings=settings,
        permissions=ChatPermissionChecker(ttl_seconds=60.0),
        backup_service=backup_service,
        bot_username="balans_test_bot",
    )
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(build_router(ctx))

    def sent_messages() -> list[SendMessage]:
        return [c for c in session.calls if isinstance(c, SendMessage)]

    # 1. Non-admin cannot /start trip.
    await dp.feed_update(
        bot,
        Update(
            update_id=1,
            message=_make_group_message(message_id=1, user_id=200, text="/start Алтай"),
        ),
    )
    assert "только администраторам" in sent_messages()[-1].text

    # 2. Admin starts trip.
    await dp.feed_update(
        bot,
        Update(
            update_id=2,
            message=_make_group_message(message_id=2, user_id=100, text="/start Алтай"),
        ),
    )
    group = await repo.get_group_by_chat_id(-100500)
    assert group is not None
    trip = await repo.get_active_trip(group.id)
    assert trip is not None and trip.name == "Алтай"

    # 3. Two users join (/join 2 and /join 2.5).
    await dp.feed_update(
        bot,
        Update(
            update_id=3,
            message=_make_group_message(message_id=3, user_id=100, first_name="Алексей", text="/join 2"),
        ),
    )
    await dp.feed_update(
        bot,
        Update(
            update_id=4,
            message=_make_group_message(message_id=4, user_id=200, first_name="Борис", text="/join 2.5"),
        ),
    )

    # 4. Cyrillic /а with expression and photo receipt — even though set_message_reaction
    # fails with TelegramNetworkError, the expense MUST stay committed in SQLite!
    await dp.feed_update(
        bot,
        Update(
            update_id=5,
            message=_make_group_message(
                message_id=55,
                user_id=100,
                first_name="Алексей",
                caption="/а 1200+350 шашлык",
                photo_file_id="AgAC_receipt_1",
            ),
        ),
    )
    snap, calc = await repo.calculate_trip_by_id(trip.id)
    assert len(snap.expenses) == 1
    assert snap.expenses[0].amount_kopecks == 1550_00
    assert snap.expenses[0].description == "шашлык"
    assert snap.expenses[0].receipt_photo_file_id == "AgAC_receipt_1"
    assert calc.total_kopecks == 1550_00
    assert any(isinstance(c, SetMessageReaction) for c in session.calls)

    # 4b. Negative refund via /a -2000 commits negative amount and lowers total.
    await dp.feed_update(
        bot,
        Update(
            update_id=501,
            message=_make_group_message(
                message_id=550,
                user_id=100,
                first_name="Алексей",
                text="/a -500 депозит квартира",
            ),
        ),
    )
    snap_after_ref, calc_after_ref = await repo.calculate_trip_by_id(trip.id)
    assert len(snap_after_ref.expenses) == 2
    assert snap_after_ref.expenses[1].amount_kopecks == -500_00
    assert snap_after_ref.expenses[1].description == "депозит квартира"
    assert calc_after_ref.total_kopecks == 1050_00

    # 5. Editing /а message triggers Direct Link hint pointing to that expense.
    await dp.feed_update(
        bot,
        Update(
            update_id=6,
            edited_message=_make_group_message(
                message_id=55,
                user_id=100,
                caption="/а 1600 шашлык",
            ),
        ),
    )
    edit_reply = sent_messages()[-1]
    assert "Mini App" in edit_reply.text
    assert edit_reply.reply_markup is not None
    btn_url = edit_reply.reply_markup.inline_keyboard[0][0].url
    assert btn_url == f"https://t.me/balans_test_bot/app?startapp=g_{group.id}_e_{snap.expenses[0].id}"

    # 6. Late joiner when expenses already exist -> receives inline choice.
    await dp.feed_update(
        bot,
        Update(
            update_id=7,
            message=_make_group_message(message_id=56, user_id=300, first_name="Виктор", text="/join 1"),
        ),
    )
    assert await repo.get_member_by_user_id(trip.id, 300) is None
    assert "уже есть траты" in sent_messages()[-1].text

    # 7. Late joiner taps "С начала поездки" callback.
    cb_msg = _make_group_message(message_id=57, user_id=42, text="choice")
    await dp.feed_update(
        bot,
        Update(
            update_id=8,
            callback_query=CallbackQuery(
                id="cb1",
                from_user=User(id=300, is_bot=False, first_name="Виктор"),
                chat_instance="ci1",
                message=cb_msg,
                data=f"join_start:{trip.id}:300:100",
            ),
        ),
    )
    assert await repo.get_member_by_user_id(trip.id, 300) is not None

    # 8. /status shows balances with color indicators, transfers, and Direct Link button.
    await dp.feed_update(
        bot,
        Update(
            update_id=9,
            message=_make_group_message(message_id=58, user_id=200, text="/status"),
        ),
    )
    status_msg = sent_messages()[-1]
    assert "Кто кому должен" in status_msg.text
    assert "🟢" in status_msg.text
    assert "🔴" in status_msg.text
    assert "<code>" in status_msg.text and "</code>\u00a0₽" in status_msg.text
    assert status_msg.reply_markup is not None
    assert (
        status_msg.reply_markup.inline_keyboard[0][0].url
        == f"https://t.me/balans_test_bot/app?startapp=g_{group.id}"
    )

    # 8b. /help highlights /a first before admin commands.
    await dp.feed_update(
        bot,
        Update(
            update_id=90,
            message=_make_group_message(message_id=580, user_id=200, text="/help"),
        ),
    )
    help_msg = sent_messages()[-1]
    assert help_msg.text.index("/a") < help_msg.text.index("/join")
    assert help_msg.text.index("/a") < help_msg.text.index("/start")

    # 9. /balans sends autonomous HTML document.
    await dp.feed_update(
        bot,
        Update(
            update_id=10,
            message=_make_group_message(message_id=59, user_id=200, text="/balans"),
        ),
    )
    doc_calls = [c for c in session.calls if isinstance(c, SendDocument)]
    assert len(doc_calls) == 1
    assert doc_calls[0].document.filename == "balans.html"

    # 10. Private /backup from BACKUP_CHAT_ID triggers online backup upload.
    await dp.feed_update(
        bot,
        Update(
            update_id=11,
            message=Message(
                message_id=60,
                date=datetime.now(UTC),
                chat=Chat(id=999, type=ChatType.PRIVATE),
                from_user=User(id=999, is_bot=False, first_name="Owner"),
                text="/backup",
            ),
        ),
    )
    doc_calls_after = [c for c in session.calls if isinstance(c, SendDocument)]
    assert len(doc_calls_after) == 2
    assert doc_calls_after[-1].chat_id == 999
    assert doc_calls_after[-1].document.filename.endswith(".db.gz")

    # 11. Group migration event preserves trip under new supergroup ID.
    await dp.feed_update(
        bot,
        Update(
            update_id=12,
            message=_make_group_message(
                message_id=61,
                chat_id=-100500,
                migrate_to_chat_id=-100999888,
            ),
        ),
    )
    migrated_group = await repo.get_group_by_chat_id(-100999888)
    assert migrated_group is not None
    active_after = await repo.get_active_trip(migrated_group.id)
    assert active_after is not None and active_after.id == trip.id

    # 12. Admin closes trip via inline confirmation callback.
    await dp.feed_update(
        bot,
        Update(
            update_id=13,
            callback_query=CallbackQuery(
                id="cb_end",
                from_user=User(id=100, is_bot=False, first_name="Алексей"),
                chat_instance="ci1",
                message=_make_group_message(message_id=62, chat_id=-100999888, text="end?"),
                data=f"end_ok:{trip.id}:100",
            ),
        ),
    )
    closed_trip = await repo.get_trip(trip.id)
    assert closed_trip is not None and closed_trip.status == "closed"


async def test_health_endpoint_checks_db_and_polling_task(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, bot_token="")
    app = create_app(settings=settings, start_bot=False, start_backup_scheduler=False)

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/health")
            assert resp.status_code == 200
            assert resp.json()["status"] == "ok"
            assert resp.json()["db"] is True

            # Simulate bot polling enabled with an alive task -> 200 OK.
            alive_task = asyncio.create_task(asyncio.sleep(60))
            app.state.runtime.bot_enabled = True
            app.state.runtime.polling_task = alive_task
            try:
                resp_alive = await client.get("/health")
                assert resp_alive.status_code == 200
                assert resp_alive.json()["bot_polling"] is True
            finally:
                alive_task.cancel()
                await asyncio.gather(alive_task, return_exceptions=True)

            # Once polling_task is done/crashed -> /health MUST return 503 degraded!
            resp_dead = await client.get("/health")
            assert resp_dead.status_code == 503
            assert resp_dead.json()["status"] == "degraded"
            assert resp_dead.json()["bot_polling"] is False


async def test_setup_bot_commands_registers_scoped_hints_and_handles_errors() -> None:
    from unittest.mock import AsyncMock

    from aiogram.exceptions import TelegramNetworkError
    from aiogram.methods import SetMyCommands

    class _CmdBot:
        def __init__(self, *, fail: bool = False) -> None:
            self.set_my_commands = AsyncMock(
                side_effect=(
                    TelegramNetworkError(method=SetMyCommands(commands=[]), message="offline")
                    if fail
                    else None
                )
            )

    ok_bot = _CmdBot()
    await setup_bot_commands(ok_bot)  # type: ignore[arg-type]
    assert ok_bot.set_my_commands.await_count == 3

    calls_by_scope = {
        call.kwargs["scope"].type: [c.command for c in call.kwargs["commands"]]
        for call in ok_bot.set_my_commands.await_args_list
    }
    assert calls_by_scope["all_group_chats"][0] == "a"
    assert "start" not in calls_by_scope["all_group_chats"]
    assert "end" not in calls_by_scope["all_group_chats"]
    assert "start" in calls_by_scope["all_chat_administrators"]
    assert "end" in calls_by_scope["all_chat_administrators"]
    assert "help" in calls_by_scope["all_private_chats"]
    assert "app" in calls_by_scope["all_private_chats"]

    # Must not raise when Telegram API is temporarily unreachable
    failing_bot = _CmdBot(fail=True)
    await setup_bot_commands(failing_bot)  # type: ignore[arg-type]
    assert failing_bot.set_my_commands.await_count == 3


async def test_private_app_command_returns_group_picker_direct_link(
    repo: TripRepository,
    tmp_path: Path,
) -> None:
    session = _FakeSession(admin_ids=set())
    bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", session=session)
    dp = Dispatcher(storage=MemoryStorage())
    ctx = BotContext(
        repo=repo,
        settings=Settings(
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            db_path=tmp_path / "bot_dm.db",
            migrations_dir=MIGRATIONS_DIR,
            backup_dir=tmp_path / "backups",
            backup_chat_id=None,
            backup_retention_days=14,
            backup_hour_utc=3,
            backup_minute_utc=0,
            mini_app_short_name="app",
            mini_app_base_url="https://test.ak1976.duckdns.org",
            default_timezone="Asia/Vladivostok",
            log_level="INFO",
            host="127.0.0.1",
            port=8000,
        ),
        permissions=ChatPermissionChecker(),
        bot_username="balans_test_bot",
    )
    dp.include_router(build_router(ctx))

    dm_msg = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=565484365, type=ChatType.PRIVATE),
        from_user=User(id=565484365, is_bot=False, first_name="Артём"),
        text="/app",
    )
    await dp.feed_update(bot, Update(update_id=1, message=dm_msg))

    sent = [c for c in session.calls if isinstance(c, SendMessage)]
    assert len(sent) == 1
    assert sent[0].reply_markup is not None
    assert (
        sent[0].reply_markup.inline_keyboard[0][0].url
        == "https://t.me/balans_test_bot/app"
    )

"""Unit tests for Mini App notification coalescing via edit_message_text."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.methods import EditMessageText

from backend.api import notify
from backend.repository import ExpenseRow

CHAT_ID = -100777


def _expense(
    *,
    expense_id: int = 1,
    trip_id: int = 1,
    amount_kopecks: int = 100_00,
    description: str = "Чай",
    payer_member_id: int = 1,
) -> ExpenseRow:
    return ExpenseRow(
        id=expense_id,
        trip_id=trip_id,
        payer_member_id=payer_member_id,
        created_by_user_id=10,
        amount_kopecks=amount_kopecks,
        description=description,
        spent_at=1_700_000_000,
        split_mode="by_family_auto",
        version=1,
        shares=(),
        receipt_photo_file_id=None,
        idempotency_key=None,
        source_message_id=None,
        created_at=1_700_000_000,
        updated_at=1_700_000_000,
        deleted_at=None,
        deleted_by_user_id=None,
    )


@pytest.fixture
def fake_bot():
    notify.reset_notification_batches()
    next_id = 0

    async def _send_message(**kwargs):
        nonlocal next_id
        next_id += 1
        return SimpleNamespace(message_id=next_id)

    bot = SimpleNamespace(
        send_message=AsyncMock(side_effect=_send_message),
        edit_message_text=AsyncMock(return_value=True),
    )
    yield bot
    notify.reset_notification_batches()


async def test_coalesces_create_update_delete_into_one_message(fake_bot) -> None:
    exp1 = _expense(expense_id=1, amount_kopecks=500_00, description="Чай")
    exp2 = _expense(expense_id=1, amount_kopecks=650_00, description="Чай")

    with patch.object(notify, "_now", return_value=100.0):
        await notify.notify_expense_created(
            fake_bot,
            CHAT_ID,
            actor_name="Артём",
            actor_user_id=10,
            payer_name="Артём",
            payer_user_id=10,
            expense=exp1,
        )
        await notify.notify_expense_updated(
            fake_bot,
            CHAT_ID,
            actor_name="Артём",
            actor_user_id=10,
            is_foreign_admin_edit=False,
            old_expense=exp1,
            new_expense=exp2,
            old_payer_name="Артём",
            new_payer_name="Артём",
        )
        await notify.notify_expense_deleted(
            fake_bot,
            CHAT_ID,
            actor_name="Артём",
            actor_user_id=10,
            is_foreign_admin_delete=False,
            expense=exp2,
            payer_name="Артём",
        )

    assert fake_bot.send_message.await_count == 1
    assert fake_bot.send_message.await_args.kwargs["disable_notification"] is True
    assert fake_bot.edit_message_text.await_count == 2

    last_edit = fake_bot.edit_message_text.await_args.kwargs
    assert last_edit["chat_id"] == CHAT_ID
    assert last_edit["message_id"] == 1
    assert last_edit["parse_mode"] == ParseMode.HTML
    lines = last_edit["text"].splitlines()
    assert lines[0] == "📝 <b>Артём</b> — изменения трат (3):"
    assert lines[1].startswith("➕ ")
    assert lines[2].startswith("✏️ ")
    assert lines[3].startswith("🗑 ")


async def test_window_expiration_starts_new_message(fake_bot) -> None:
    now = 0.0
    exp = _expense()

    with patch.object(notify, "_now", lambda: now):
        for ts in (0.0, 170.0, 340.0, 521.0):
            now = ts
            await notify.notify_expense_created(
                fake_bot,
                CHAT_ID,
                actor_name="Артём",
                actor_user_id=10,
                payer_name="Артём",
                payer_user_id=10,
                expense=exp,
            )

    assert fake_bot.send_message.await_count == 2
    assert fake_bot.edit_message_text.await_count == 2
    assert "(3):" in fake_bot.edit_message_text.await_args.kwargs["text"]


async def test_other_actor_and_trip_closed_reset_batch(fake_bot) -> None:
    exp = _expense()

    with patch.object(notify, "_now", return_value=10.0):
        await notify.notify_expense_created(
            fake_bot,
            CHAT_ID,
            actor_name="Артём",
            actor_user_id=10,
            payer_name="Артём",
            payer_user_id=10,
            expense=exp,
        )
        await notify.notify_expense_created(
            fake_bot,
            CHAT_ID,
            actor_name="Елена",
            actor_user_id=20,
            payer_name="Елена",
            payer_user_id=20,
            expense=exp,
        )
        with patch.object(notify, "format_status_text", return_value="Итоги"):
            await notify.notify_trip_closed(
                fake_bot,
                CHAT_ID,
                actor_name="Артём",
                snapshot=None,  # type: ignore[arg-type]
                calc=None,  # type: ignore[arg-type]
            )
        await notify.notify_expense_created(
            fake_bot,
            CHAT_ID,
            actor_name="Елена",
            actor_user_id=20,
            payer_name="Елена",
            payer_user_id=20,
            expense=exp,
        )

    assert fake_bot.send_message.await_count == 4
    fake_bot.edit_message_text.assert_not_awaited()


async def test_foreign_admin_loud_does_not_mix_with_silent(fake_bot) -> None:
    exp1 = _expense(amount_kopecks=100_00)
    exp2 = _expense(amount_kopecks=200_00)

    with patch.object(notify, "_now", return_value=50.0):
        await notify.notify_expense_updated(
            fake_bot,
            CHAT_ID,
            actor_name="Артём",
            actor_user_id=10,
            is_foreign_admin_edit=False,
            old_expense=exp1,
            new_expense=exp2,
            old_payer_name="Артём",
            new_payer_name="Артём",
        )
        await notify.notify_expense_updated(
            fake_bot,
            CHAT_ID,
            actor_name="Артём",
            actor_user_id=10,
            is_foreign_admin_edit=True,
            old_expense=exp1,
            new_expense=exp2,
            old_payer_name="Елена",
            new_payer_name="Елена",
        )
        await notify.notify_expense_deleted(
            fake_bot,
            CHAT_ID,
            actor_name="Артём",
            actor_user_id=10,
            is_foreign_admin_delete=True,
            expense=exp2,
            payer_name="Елена",
        )

    assert [c.kwargs["disable_notification"] for c in fake_bot.send_message.await_args_list] == [
        True,
        False,
    ]
    fake_bot.edit_message_text.assert_awaited_once()
    edit_kwargs = fake_bot.edit_message_text.await_args.kwargs
    assert edit_kwargs["message_id"] == 2
    assert edit_kwargs["text"].startswith("🛡 <b>Админ Артём</b> — изменения трат (2):")


async def test_edit_api_error_falls_back_to_send_message(fake_bot) -> None:
    with patch.object(notify, "_now", return_value=10.0):
        await notify.notify_expense_created(
            fake_bot,
            CHAT_ID,
            actor_name="Артём",
            actor_user_id=10,
            payer_name="Артём",
            payer_user_id=10,
            expense=_expense(description="Первое"),
        )
        fake_bot.edit_message_text.side_effect = TelegramAPIError(
            method=EditMessageText(text="x"),
            message="message to edit not found",
        )
        await notify.notify_expense_created(
            fake_bot,
            CHAT_ID,
            actor_name="Артём",
            actor_user_id=10,
            payer_name="Артём",
            payer_user_id=10,
            expense=_expense(description="Второе"),
        )
        fake_bot.edit_message_text.side_effect = None
        await notify.notify_expense_created(
            fake_bot,
            CHAT_ID,
            actor_name="Артём",
            actor_user_id=10,
            payer_name="Артём",
            payer_user_id=10,
            expense=_expense(description="Третье"),
        )

    assert fake_bot.send_message.await_count == 2
    last_edit = fake_bot.edit_message_text.await_args.kwargs
    assert last_edit["message_id"] == 2
    assert "Первое" not in last_edit["text"]
    assert "Второе" in last_edit["text"] and "Третье" in last_edit["text"]


async def test_overflow_above_limit_starts_new_message(fake_bot) -> None:
    with patch.object(notify, "_now", return_value=10.0):
        await notify.notify_expense_created(
            fake_bot,
            CHAT_ID,
            actor_name="Артём",
            actor_user_id=10,
            payer_name="Артём",
            payer_user_id=10,
            expense=_expense(description="а" * 1950),
        )
        await notify.notify_expense_created(
            fake_bot,
            CHAT_ID,
            actor_name="Артём",
            actor_user_id=10,
            payer_name="Артём",
            payer_user_id=10,
            expense=_expense(description="б" * 1950),
        )
        await notify.notify_expense_created(
            fake_bot,
            CHAT_ID,
            actor_name="Артём",
            actor_user_id=10,
            payer_name="Артём",
            payer_user_id=10,
            expense=_expense(description="Короткое"),
        )

    assert fake_bot.send_message.await_count == 2
    fake_bot.edit_message_text.assert_awaited_once()
    assert fake_bot.edit_message_text.await_args.kwargs["message_id"] == 2


async def test_different_trip_id_does_not_coalesce(fake_bot) -> None:
    with patch.object(notify, "_now", return_value=10.0):
        await notify.notify_expense_created(
            fake_bot,
            CHAT_ID,
            actor_name="Артём",
            actor_user_id=10,
            payer_name="Артём",
            payer_user_id=10,
            expense=_expense(trip_id=1, description="Поездка 1"),
        )
        await notify.notify_expense_created(
            fake_bot,
            CHAT_ID,
            actor_name="Артём",
            actor_user_id=10,
            payer_name="Артём",
            payer_user_id=10,
            expense=_expense(trip_id=2, description="Поездка 2"),
        )

    assert fake_bot.send_message.await_count == 2
    fake_bot.edit_message_text.assert_not_awaited()


async def test_batch_collapses_into_expandable_blockquote_at_four_entries(fake_bot) -> None:
    with patch.object(notify, "_now", return_value=10.0):
        for idx in range(1, 5):
            await notify.notify_expense_created(
                fake_bot,
                CHAT_ID,
                actor_name="Артём",
                actor_user_id=10,
                payer_name="Артём",
                payer_user_id=10,
                expense=_expense(expense_id=idx, description=f"Позиция {idx}"),
            )

    assert fake_bot.send_message.await_count == 1
    assert fake_bot.edit_message_text.await_count == 3

    # 3 entries -> still plain (not collapsed)
    third_text = fake_bot.edit_message_text.await_args_list[1].kwargs["text"]
    assert "<blockquote expandable>" not in third_text

    # 4 entries -> wrapped in <blockquote expandable>
    fourth_text = fake_bot.edit_message_text.await_args_list[2].kwargs["text"]
    assert fourth_text.startswith("📝 <b>Артём</b> — изменения трат (4):\n<blockquote expandable>")
    assert fourth_text.endswith("</blockquote>")

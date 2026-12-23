"""Unit tests for Mini App notification coalescing via edit_message_text."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.methods import EditMessageText

from backend.api import notify
from backend.calc import ExpenseShareInput, SplitMode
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


async def test_expense_updated_includes_date_and_split_diff(fake_bot) -> None:
    member_names = {1: "Aleksey Kochetkov", 2: "Dmitry Petrov", 3: "Максим"}
    old_exp = ExpenseRow(
        id=10,
        trip_id=1,
        payer_member_id=3,
        created_by_user_id=30,
        amount_kopecks=13770_00,
        description="кафе",
        spent_at=1_784_346_540,  # 2026-07-18 13:49 Asia/Vladivostok
        split_mode=SplitMode.BY_FAMILY_AUTO,
        version=1,
        shares=(),
        receipt_photo_file_id=None,
        idempotency_key=None,
        source_message_id=None,
        created_at=1_784_346_540,
        updated_at=1_784_346_540,
        deleted_at=None,
        deleted_by_user_id=None,
    )
    new_exp = ExpenseRow(
        id=10,
        trip_id=1,
        payer_member_id=3,
        created_by_user_id=30,
        amount_kopecks=13770_00,
        description="кафе",
        spent_at=1_784_346_540,
        split_mode=SplitMode.SELECTED,
        version=2,
        shares=(
            ExpenseShareInput(member_id=1, weight_x100=300),
            ExpenseShareInput(member_id=2, weight_x100=300),
        ),
        receipt_photo_file_id=None,
        idempotency_key=None,
        source_message_id=None,
        created_at=1_784_346_540,
        updated_at=1_784_346_540,
        deleted_at=None,
        deleted_by_user_id=None,
    )

    with patch.object(notify, "_now", return_value=10.0):
        await notify.notify_expense_updated(
            fake_bot,
            CHAT_ID,
            actor_name="Aleksey Kochetkov",
            actor_user_id=10,
            is_foreign_admin_edit=True,
            old_expense=old_exp,
            new_expense=new_exp,
            old_payer_name="Максим",
            new_payer_name="Максим",
            timezone_name="Asia/Vladivostok",
            member_names=member_names,
        )

    sent_text = fake_bot.send_message.await_args.kwargs["text"]
    assert "18.07" in sent_text
    assert "13:49" in sent_text
    assert "на всех → <b>выбранные (Aleksey, Dmitry)</b>" in sent_text


async def test_expense_deleted_includes_date_and_created_includes_custom_split(fake_bot) -> None:
    member_names = {1: "Aleksey", 2: "Dmitry"}
    exp = ExpenseRow(
        id=11,
        trip_id=1,
        payer_member_id=1,
        created_by_user_id=10,
        amount_kopecks=400_00,
        description="стоянка",
        spent_at=1_784_367_300,  # 2026-07-18 19:35 Asia/Vladivostok
        split_mode=SplitMode.EXACT_AMOUNTS,
        version=1,
        shares=(
            ExpenseShareInput(member_id=1, amount_kopecks=200_00),
            ExpenseShareInput(member_id=2, amount_kopecks=200_00),
        ),
        receipt_photo_file_id=None,
        idempotency_key=None,
        source_message_id=None,
        created_at=1_784_367_300,
        updated_at=1_784_367_300,
        deleted_at=None,
        deleted_by_user_id=None,
    )

    with patch.object(notify, "_now", return_value=10.0):
        await notify.notify_expense_created(
            fake_bot,
            CHAT_ID,
            actor_name="Aleksey",
            actor_user_id=10,
            payer_name="Aleksey",
            payer_user_id=10,
            expense=exp,
            timezone_name="Asia/Vladivostok",
            member_names=member_names,
        )
        await notify.notify_expense_deleted(
            fake_bot,
            CHAT_ID,
            actor_name="Aleksey",
            actor_user_id=10,
            is_foreign_admin_delete=False,
            expense=exp,
            payer_name="Aleksey",
            timezone_name="Asia/Vladivostok",
        )

    first_text = fake_bot.send_message.await_args.kwargs["text"]
    assert "точные суммы (Aleksey 200\u00a0₽, Dmitry 200\u00a0₽)" in first_text
    batch_text = fake_bot.edit_message_text.await_args.kwargs["text"]
    assert "18.07" in batch_text
    assert "19:35" in batch_text


async def test_selected_weight_change_and_period_time_and_capping(fake_bot) -> None:
    member_names = {1: "Aleksey", 2: "Dmitry"}
    old_exp = ExpenseRow(
        id=12,
        trip_id=1,
        payer_member_id=1,
        created_by_user_id=10,
        amount_kopecks=1000_00,
        description="кафе",
        spent_at=1_784_346_540,
        split_mode=SplitMode.SELECTED,
        version=1,
        shares=(
            ExpenseShareInput(member_id=1, weight_x100=300),
            ExpenseShareInput(member_id=2, weight_x100=200),
        ),
        receipt_photo_file_id=None,
        idempotency_key=None,
        source_message_id=None,
        created_at=1_784_346_540,
        updated_at=1_784_346_540,
        deleted_at=None,
        deleted_by_user_id=None,
    )
    new_exp = ExpenseRow(
        id=12,
        trip_id=1,
        payer_member_id=1,
        created_by_user_id=10,
        amount_kopecks=1000_00,
        description="кафе",
        spent_at=1_784_346_540,
        split_mode=SplitMode.SELECTED,
        version=2,
        shares=(
            ExpenseShareInput(member_id=1, weight_x100=100),
            ExpenseShareInput(member_id=2, weight_x100=100),
        ),
        receipt_photo_file_id=None,
        idempotency_key=None,
        source_message_id=None,
        created_at=1_784_346_540,
        updated_at=1_784_346_540,
        deleted_at=None,
        deleted_by_user_id=None,
    )

    with patch.object(notify, "_now", return_value=10.0):
        await notify.notify_expense_updated(
            fake_bot,
            CHAT_ID,
            actor_name="Aleksey",
            actor_user_id=10,
            is_foreign_admin_edit=False,
            old_expense=old_exp,
            new_expense=new_exp,
            old_payer_name="Aleksey",
            new_payer_name="Aleksey",
            timezone_name="Asia/Vladivostok",
            member_names=member_names,
        )

    sent_text = fake_bot.send_message.await_args.kwargs["text"]
    assert "выбранные (Aleksey ×3, Dmitry ×2) → <b>выбранные (Aleksey ×1, Dmitry ×1)</b>" in sent_text

    # Non-midnight period bounds include HH:MM
    periods_text = notify.format_periods_summary(
        [(200, 1_784_346_540, 1_784_367_300)],
        "Asia/Vladivostok",
        now_ts=1_784_346_540,
    )
    assert "18.07 13:49–18.07 19:35: 2 чел." == periods_text

    # Capping prevents Telegram 4096-char overflow
    many_names = {i: f"УчастникНомер{i}ОченьДлинноеИмя" for i in range(1, 40)}
    many_shares = tuple(ExpenseShareInput(member_id=i, weight_x100=100) for i in range(1, 40))
    big_exp = ExpenseRow(
        id=13,
        trip_id=1,
        payer_member_id=1,
        created_by_user_id=10,
        amount_kopecks=1000_00,
        description="большой",
        spent_at=1_784_346_540,
        split_mode=SplitMode.SELECTED,
        version=1,
        shares=many_shares,
        receipt_photo_file_id=None,
        idempotency_key=None,
        source_message_id=None,
        created_at=1_784_346_540,
        updated_at=1_784_346_540,
        deleted_at=None,
        deleted_by_user_id=None,
    )
    capped = notify.format_split_summary(big_exp, many_names)
    assert "… ещё " in capped
    assert len(capped) < 350

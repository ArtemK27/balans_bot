"""Safe group chat notifications triggered by Mini App actions.

Per AGENTS.md: Telegram API failures are logged and never roll back DB writes.
Per SPEC.md:
- New expense, own expense edit/delete, family composition changes -> quiet (disable_notification=True)
- Admin editing/deleting someone else's expense, closing a trip -> loud (disable_notification=False)
"""

from __future__ import annotations

import html
import logging

from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError

from backend.bot.router import format_status_text
from backend.calc import TripCalculation, format_persons, format_rubles
from backend.repository import ExpenseRow, Trip, TripSnapshot

logger = logging.getLogger(__name__)


async def _send_safe(
    bot: Bot | None,
    chat_id: int,
    text: str,
    *,
    silent: bool,
) -> None:
    if bot is None:
        return
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_notification=silent,
        )
    except TelegramAPIError as exc:
        logger.warning("Mini App notification failed for chat_id=%s: %s", chat_id, exc)


async def notify_expense_created(
    bot: Bot | None,
    chat_id: int,
    *,
    actor_name: str,
    actor_user_id: int,
    payer_name: str,
    payer_user_id: int,
    expense: ExpenseRow,
) -> None:
    amt = html.escape(format_rubles(expense.amount_kopecks, nbsp=True))
    desc = html.escape(expense.description)
    if actor_user_id != payer_user_id:
        header = (
            f"<b>{html.escape(actor_name)}</b> внёс(ла) за "
            f"<b>{html.escape(payer_name)}</b>: <b>{amt}</b>"
        )
    else:
        header = f"<b>{html.escape(payer_name)}</b> добавил(а) трату: <b>{amt}</b>"
    await _send_safe(bot, chat_id, f"{header}\n{desc}", silent=True)


async def notify_expense_updated(
    bot: Bot | None,
    chat_id: int,
    *,
    actor_name: str,
    is_foreign_admin_edit: bool,
    old_expense: ExpenseRow,
    new_expense: ExpenseRow,
    old_payer_name: str,
    new_payer_name: str,
) -> None:
    changes: list[str] = []
    if old_expense.amount_kopecks != new_expense.amount_kopecks:
        old_amt = html.escape(format_rubles(old_expense.amount_kopecks, nbsp=True))
        new_amt = html.escape(format_rubles(new_expense.amount_kopecks, nbsp=True))
        changes.append(f"сумма: {old_amt} → <b>{new_amt}</b>")
    if old_expense.description != new_expense.description:
        changes.append(
            f"описание: «{html.escape(old_expense.description)}» → «{html.escape(new_expense.description)}»"
        )
    if old_expense.payer_member_id != new_expense.payer_member_id:
        changes.append(
            f"плательщик: {html.escape(old_payer_name)} → {html.escape(new_payer_name)}"
        )
    if old_expense.split_mode != new_expense.split_mode or old_expense.shares != new_expense.shares:
        changes.append("изменено распределение")

    diff_text = "; ".join(changes) if changes else "обновлены параметры"
    prefix = "Админ " if is_foreign_admin_edit else ""
    text = (
        f"{prefix}<b>{html.escape(actor_name)}</b> изменил(а) трату "
        f"«{html.escape(new_expense.description)}»:\n{diff_text}"
    )
    await _send_safe(bot, chat_id, text, silent=not is_foreign_admin_edit)


async def notify_expense_deleted(
    bot: Bot | None,
    chat_id: int,
    *,
    actor_name: str,
    is_foreign_admin_delete: bool,
    expense: ExpenseRow,
    payer_name: str,
) -> None:
    amt = html.escape(format_rubles(expense.amount_kopecks, nbsp=True))
    desc = html.escape(expense.description)
    prefix = "Админ " if is_foreign_admin_delete else ""
    text = (
        f"{prefix}<b>{html.escape(actor_name)}</b> удалил(а) трату: "
        f"<b>{amt}</b> — {desc} ({html.escape(payer_name)})"
    )
    await _send_safe(bot, chat_id, text, silent=not is_foreign_admin_delete)


async def notify_member_change(
    bot: Bot | None,
    chat_id: int,
    *,
    text: str,
) -> None:
    await _send_safe(bot, chat_id, text, silent=True)


async def notify_trip_created(
    bot: Bot | None,
    chat_id: int,
    *,
    actor_name: str,
    trip: Trip,
) -> None:
    text = (
        f"<b>{html.escape(actor_name)}</b> создал(а) поездку "
        f"<b>«{html.escape(trip.name)}»</b> в Mini App."
    )
    await _send_safe(bot, chat_id, text, silent=True)


async def notify_trip_closed(
    bot: Bot | None,
    chat_id: int,
    *,
    actor_name: str,
    snapshot: TripSnapshot,
    calc: TripCalculation,
) -> None:
    text = (
        f"<b>{html.escape(actor_name)}</b> завершил(а) поездку в Mini App.\n\n"
        + format_status_text(snapshot, calc)
    )
    await _send_safe(bot, chat_id, text, silent=False)


def format_member_join_notice(display_name: str, persons_x100: int, start_mode: str) -> str:
    mode_str = "с начала поездки" if start_mode == "trip_start" else "с текущего момента"
    return (
        f"<b>{html.escape(display_name)}</b> присоединился(ась) к поездке "
        f"с долей {html.escape(format_persons(persons_x100))} ({mode_str})."
    )

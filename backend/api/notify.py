"""Safe group chat notifications triggered by Mini App actions.

Per AGENTS.md: Telegram API failures are logged and never roll back DB writes.
Per SPEC.md:
- New expense, own expense edit/delete, family composition changes -> quiet (disable_notification=True)
- Admin editing/deleting someone else's expense, closing a trip -> loud (disable_notification=False)

Rapid sequences of expense notifications from the same user in the same chat
within COALESCE_WINDOW_SECONDS are sent immediately on the first action and
coalesced into that same message via edit_message_text on subsequent actions.
"""

from __future__ import annotations

import asyncio
import html
import logging
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from time import monotonic as _now
from weakref import WeakValueDictionary
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardMarkup

from backend.bot.keyboards import mini_app_keyboard
from backend.bot.router import format_status_text
from backend.calc import SplitMode, TripCalculation, format_persons, format_rubles
from backend.repository import ExpenseRow, Trip, TripSnapshot

logger = logging.getLogger(__name__)

COALESCE_WINDOW_SECONDS = 180.0
MAX_COALESCED_TEXT_LEN = 3800
COLLAPSE_BATCH_THRESHOLD = 4
_MAX_TRACKED_CHATS = 512


@dataclass
class _Batch:
    trip_id: int
    actor_user_id: int
    actor_name: str
    silent: bool
    is_foreign_admin: bool
    message_id: int
    entries: list[str]
    updated_at: float


_batches: OrderedDict[int, _Batch] = OrderedDict()
_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()


def reset_notification_batches() -> None:
    """Clear in-memory coalescing state (useful for tests)."""
    _batches.clear()
    _locks.clear()


def _chat_lock(chat_id: int) -> asyncio.Lock:
    lock = _locks.get(chat_id)
    if lock is None:
        lock = asyncio.Lock()
        _locks[chat_id] = lock
    return lock


def _format_batch_text(batch: _Batch, entries: list[str]) -> str:
    if batch.is_foreign_admin:
        header = (
            f"🛡 <b>Админ {html.escape(batch.actor_name)}</b> — "
            f"изменения трат ({len(entries)}):"
        )
    else:
        header = (
            f"📝 <b>{html.escape(batch.actor_name)}</b> — "
            f"изменения трат ({len(entries)}):"
        )
    body = "\n".join(entries)
    if len(entries) >= COLLAPSE_BATCH_THRESHOLD:
        return f"{header}\n<blockquote expandable>{body}</blockquote>"
    return f"{header}\n{body}"


def format_days_ru(days: int) -> str:
    """Format an integer day count with Russian pluralization (1 день, 2 дня, 5 дней)."""
    n = abs(days)
    mod100 = n % 100
    mod10 = n % 10
    if 11 <= mod100 <= 14:
        word = "дней"
    elif mod10 == 1:
        word = "день"
    elif 2 <= mod10 <= 4:
        word = "дня"
    else:
        word = "дней"
    return f"{days} {word}"


def _resolve_tz(timezone_name: str) -> tzinfo:
    try:
        return ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return UTC


def format_short_dt(
    ts: int,
    timezone_name: str,
    *,
    now_ts: int | None = None,
) -> str:
    """Format timestamp compactly in trip timezone: '18.07 13:49' (with year if different)."""
    tz = _resolve_tz(timezone_name)
    dt = datetime.fromtimestamp(ts, tz=tz)
    now_dt = (
        datetime.fromtimestamp(now_ts, tz=tz)
        if now_ts is not None
        else datetime.now(tz=tz)
    )
    if dt.year == now_dt.year:
        return dt.strftime("%d.%m %H:%M")
    return dt.strftime("%d.%m.%Y %H:%M")


def _format_period_bound(
    ts: int,
    timezone_name: str,
    *,
    now_ts: int | None = None,
) -> str:
    """Format a period boundary: date only at 00:00 local time, otherwise date + HH:MM."""
    tz = _resolve_tz(timezone_name)
    dt = datetime.fromtimestamp(ts, tz=tz)
    now_dt = (
        datetime.fromtimestamp(now_ts, tz=tz)
        if now_ts is not None
        else datetime.now(tz=tz)
    )
    has_time = dt.hour != 0 or dt.minute != 0
    if dt.year == now_dt.year:
        return dt.strftime("%d.%m %H:%M" if has_time else "%d.%m")
    return dt.strftime("%d.%m.%Y %H:%M" if has_time else "%d.%m.%Y")


def _join_capped(items: list[str], *, sep: str = ", ", max_chars: int = 240) -> str:
    """Join items without exceeding max_chars, appending '… ещё N' on overflow."""
    if not items:
        return ""
    shown: list[str] = []
    used = 0
    for idx, item in enumerate(items):
        remaining = len(items) - idx
        add_len = len(item) + (len(sep) if shown else 0)
        if shown and used + add_len > max_chars:
            return f"{sep.join(shown)}{sep}… ещё {remaining}"
        shown.append(item)
        used += add_len
    return sep.join(shown)


def _is_same_local_day(ts: int, timezone_name: str, *, now_ts: int | None = None) -> bool:
    tz = _resolve_tz(timezone_name)
    dt = datetime.fromtimestamp(ts, tz=tz)
    now_dt = (
        datetime.fromtimestamp(now_ts, tz=tz)
        if now_ts is not None
        else datetime.now(tz=tz)
    )
    return dt.date() == now_dt.date()


def build_short_member_names(member_names: Mapping[int, str]) -> dict[int, str]:
    """Shorten display names to first word (+ last initial on collision)."""
    parsed: list[tuple[int, str, str, str, str, str]] = []
    for mid, raw_name in member_names.items():
        trimmed = raw_name.strip()
        parts = trimmed.split()
        first = parts[0] if parts else trimmed
        second = parts[1] if len(parts) > 1 else ""
        initial = second[0] if second else ""
        parsed.append((mid, trimmed, first, first.casefold(), initial, initial.casefold()))

    first_counts: dict[str, int] = {}
    for _, _, _, first_key, _, _ in parsed:
        first_counts[first_key] = first_counts.get(first_key, 0) + 1

    with_initial_counts: dict[tuple[str, str], int] = {}
    for _, _, _, first_key, initial, initial_key in parsed:
        if first_counts.get(first_key, 0) > 1 and initial:
            key = (first_key, initial_key)
            with_initial_counts[key] = with_initial_counts.get(key, 0) + 1

    result: dict[int, str] = {}
    for mid, full, first, first_key, initial, initial_key in parsed:
        if first_counts.get(first_key, 0) <= 1 or not initial:
            result[mid] = first
        elif with_initial_counts.get((first_key, initial_key), 0) <= 1:
            result[mid] = f"{first} {initial}."
        else:
            result[mid] = full
    return result


def format_split_summary(
    expense: ExpenseRow,
    member_names: Mapping[int, str] | None = None,
    *,
    include_selected_weights: bool = False,
) -> str:
    """Human-readable compact summary of an expense's split mode and shares (plain text)."""
    mode = expense.split_mode
    if mode == SplitMode.BY_FAMILY_AUTO:
        return "на всех"

    short = build_short_member_names(member_names) if member_names else {}

    def _name(mid: int) -> str:
        return short.get(mid) or (member_names.get(mid) if member_names else None) or f"#{mid}"

    if mode == SplitMode.SELECTED:
        if include_selected_weights:
            parts = [
                (
                    f"{_name(s.member_id)} ×{format_persons(s.weight_x100)}"
                    if s.weight_x100 is not None and s.weight_x100 > 0
                    else _name(s.member_id)
                )
                for s in expense.shares
            ]
        else:
            parts = [_name(s.member_id) for s in expense.shares]
        if parts:
            return f"выбранные ({_join_capped(parts)})"
        return "выбранные"

    if mode == SplitMode.CUSTOM_WEIGHTS:
        parts = [
            f"{_name(s.member_id)} ×{format_persons(s.weight_x100)}"
            for s in expense.shares
            if s.weight_x100 is not None and s.weight_x100 > 0
        ]
        if parts:
            return f"свои доли ({_join_capped(parts)})"
        return "свои доли"

    if mode == SplitMode.EXACT_AMOUNTS:
        parts = [
            f"{_name(s.member_id)} {format_rubles(s.amount_kopecks, nbsp=True)}"
            for s in expense.shares
            if s.amount_kopecks is not None and s.amount_kopecks != 0
        ]
        if parts:
            return f"точные суммы ({_join_capped(parts)})"
        return "точные суммы"

    return str(mode)


def format_periods_summary(
    periods: list[tuple[int, int, int | None]],
    timezone_name: str,
    *,
    now_ts: int | None = None,
) -> str:
    """Format member participation periods compactly: '18.07–20.07: 2 чел.; с 20.07: 3 чел.'."""
    if not periods:
        return "нет периодов"
    parts: list[str] = []
    for persons_x100, start_at, end_at in periods:
        start_s = _format_period_bound(start_at, timezone_name, now_ts=now_ts)
        persons_s = format_persons(persons_x100)
        if end_at is None:
            parts.append(f"с {start_s}: {persons_s} чел.")
        else:
            end_s = _format_period_bound(end_at, timezone_name, now_ts=now_ts)
            parts.append(f"{start_s}–{end_s}: {persons_s} чел.")
    return _join_capped(parts, sep="; ", max_chars=300)


async def _send_safe(
    bot: Bot | None,
    chat_id: int,
    text: str,
    *,
    silent: bool,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> int | None:
    if bot is None:
        return None
    try:
        msg = await bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_notification=silent,
            reply_markup=reply_markup,
        )
        return getattr(msg, "message_id", None)
    except TelegramAPIError as exc:
        logger.warning("Mini App notification failed for chat_id=%s: %s", chat_id, exc)
        return None


async def _send_standalone(
    bot: Bot | None,
    chat_id: int,
    text: str,
    *,
    silent: bool,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> int | None:
    if bot is None:
        return None
    async with _chat_lock(chat_id):
        _batches.pop(chat_id, None)
        return await _send_safe(
            bot,
            chat_id,
            text,
            silent=silent,
            reply_markup=reply_markup,
        )


async def _send_or_coalesce(
    bot: Bot | None,
    chat_id: int,
    *,
    trip_id: int,
    actor_user_id: int | None,
    actor_name: str,
    silent: bool,
    is_foreign_admin: bool,
    single_text: str,
    bullet_entry: str,
) -> None:
    if bot is None:
        return

    async with _chat_lock(chat_id):
        now = _now()
        existing = _batches.get(chat_id)

        if (
            actor_user_id is not None
            and existing is not None
            and existing.trip_id == trip_id
            and existing.actor_user_id == actor_user_id
            and existing.silent == silent
            and existing.is_foreign_admin == is_foreign_admin
            and (now - existing.updated_at) <= COALESCE_WINDOW_SECONDS
        ):
            candidate_entries = [*existing.entries, bullet_entry]
            combined = _format_batch_text(existing, candidate_entries)
            if len(combined) <= MAX_COALESCED_TEXT_LEN:
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id,
                        message_id=existing.message_id,
                        text=combined,
                        parse_mode=ParseMode.HTML,
                    )
                    existing.entries = candidate_entries
                    existing.updated_at = now
                    if _batches.get(chat_id) is existing:
                        _batches.move_to_end(chat_id)
                    return
                except TelegramAPIError as exc:
                    logger.warning(
                        "Mini App notification edit failed for chat_id=%s: %s",
                        chat_id,
                        exc,
                    )

        _batches.pop(chat_id, None)
        message_id = await _send_safe(bot, chat_id, single_text, silent=silent)
        if actor_user_id is not None and isinstance(message_id, int):
            _batches[chat_id] = _Batch(
                trip_id=trip_id,
                actor_user_id=actor_user_id,
                actor_name=actor_name,
                silent=silent,
                is_foreign_admin=is_foreign_admin,
                message_id=message_id,
                entries=[bullet_entry],
                updated_at=now,
            )
            _batches.move_to_end(chat_id)
            while len(_batches) > _MAX_TRACKED_CHATS:
                _batches.popitem(last=False)


async def notify_expense_created(
    bot: Bot | None,
    chat_id: int,
    *,
    actor_name: str,
    actor_user_id: int,
    payer_name: str,
    payer_user_id: int,
    expense: ExpenseRow,
    timezone_name: str | None = None,
    member_names: Mapping[int, str] | None = None,
) -> None:
    amt = html.escape(format_rubles(expense.amount_kopecks, nbsp=True))
    desc = html.escape(expense.description)
    review_suffix = " · <i>уточнить</i> 👀" if expense.needs_review else ""
    review_bullet = " 👀" if expense.needs_review else ""
    is_refund = expense.amount_kopecks < 0
    icon = "↩️" if is_refund else "➕"

    date_part = ""
    if timezone_name and not _is_same_local_day(expense.spent_at, timezone_name):
        date_part = html.escape(format_short_dt(expense.spent_at, timezone_name))

    split_part = ""
    if expense.split_mode != SplitMode.BY_FAMILY_AUTO:
        split_part = html.escape(format_split_summary(expense, member_names))

    meta_bits: list[str] = []
    if date_part:
        meta_bits.append(date_part)
    if split_part:
        meta_bits.append(split_part)
    single_meta = f"\n<i>{' · '.join(meta_bits)}</i>" if meta_bits else ""
    bullet_meta = f" <i>({', '.join(meta_bits)})</i>" if meta_bits else ""

    if actor_user_id != payer_user_id:
        action = "внёс(ла) возврат за" if is_refund else "внёс(ла) за"
        header = (
            f"{icon} <b>{html.escape(actor_name)}</b> {action} "
            f"<b>{html.escape(payer_name)}</b> · <b>{amt}</b>"
        )
        bullet = (
            f"{icon} <b>{amt}</b> · «{desc}» <i>(за {html.escape(payer_name)})</i>"
            f"{bullet_meta}{review_bullet}"
        )
    else:
        suffix = " <i>(возврат)</i>" if is_refund else ""
        header = f"{icon} <b>{html.escape(payer_name)}</b> · <b>{amt}</b>{suffix}"
        bullet = f"{icon} <b>{amt}</b> · «{desc}»{bullet_meta}{review_bullet}"

    await _send_or_coalesce(
        bot,
        chat_id,
        trip_id=expense.trip_id,
        actor_user_id=actor_user_id,
        actor_name=actor_name,
        silent=True,
        is_foreign_admin=False,
        single_text=f"{header}\n«{desc}»{review_suffix}{single_meta}",
        bullet_entry=bullet,
    )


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
    actor_user_id: int | None = None,
    timezone_name: str | None = None,
    member_names: Mapping[int, str] | None = None,
) -> None:
    single_changes: list[str] = []
    bullet_changes: list[str] = []
    if old_expense.amount_kopecks != new_expense.amount_kopecks:
        old_amt = html.escape(format_rubles(old_expense.amount_kopecks, nbsp=True))
        new_amt = html.escape(format_rubles(new_expense.amount_kopecks, nbsp=True))
        single_changes.append(f"сумма: {old_amt} → <b>{new_amt}</b>")
        bullet_changes.append(f"{old_amt} → <b>{new_amt}</b>")
    if old_expense.description != new_expense.description:
        diff_desc = (
            f"название: «{html.escape(old_expense.description)}» → "
            f"«{html.escape(new_expense.description)}»"
        )
        single_changes.append(diff_desc)
        bullet_changes.append(diff_desc)
    if old_expense.payer_member_id != new_expense.payer_member_id:
        diff_payer = (
            f"плательщик: {html.escape(old_payer_name)} → "
            f"<b>{html.escape(new_payer_name)}</b>"
        )
        single_changes.append(diff_payer)
        bullet_changes.append(diff_payer)
    if old_expense.spent_at != new_expense.spent_at:
        if timezone_name:
            old_dt = html.escape(format_short_dt(old_expense.spent_at, timezone_name))
            new_dt = html.escape(format_short_dt(new_expense.spent_at, timezone_name))
            diff_dt = f"дата: {old_dt} → <b>{new_dt}</b>"
        else:
            diff_dt = "изменена дата"
        single_changes.append(diff_dt)
        bullet_changes.append(diff_dt)
    if old_expense.split_mode != new_expense.split_mode or old_expense.shares != new_expense.shares:
        old_raw = format_split_summary(old_expense, member_names)
        new_raw = format_split_summary(new_expense, member_names)
        if (
            old_raw == new_raw
            and old_expense.split_mode == SplitMode.SELECTED
            and new_expense.split_mode == SplitMode.SELECTED
        ):
            old_raw = format_split_summary(
                old_expense, member_names, include_selected_weights=True
            )
            new_raw = format_split_summary(
                new_expense, member_names, include_selected_weights=True
            )
        old_split = html.escape(old_raw)
        new_split = html.escape(new_raw)
        if old_split != new_split:
            diff_split = f"распределение: {old_split} → <b>{new_split}</b>"
        else:
            diff_split = f"распределение: <b>{new_split}</b>"
        single_changes.append(diff_split)
        bullet_changes.append(diff_split)
    if old_expense.needs_review != new_expense.needs_review:
        flag_text = "пометка «Уточнить» 👀" if new_expense.needs_review else "снята пометка 👀"
        single_changes.append(flag_text)
        bullet_changes.append(flag_text)

    if not single_changes:
        single_changes.append("обновлены параметры")
        bullet_changes.append("обновлены параметры")

    desc = html.escape(new_expense.description)
    date_tag = (
        f" <i>({html.escape(format_short_dt(new_expense.spent_at, timezone_name))})</i>"
        if timezone_name
        else ""
    )
    if is_foreign_admin_edit:
        title = (
            f"🛡 <b>Админ {html.escape(actor_name)}</b> изменил(а) трату "
            f"<b>«{desc}»</b>{date_tag}:"
        )
    else:
        title = (
            f"✏️ <b>{html.escape(actor_name)}</b> изменил(а) трату "
            f"<b>«{desc}»</b>{date_tag}:"
        )

    diff_lines = "\n".join(f"• {c}" for c in single_changes)
    text = f"{title}\n{diff_lines}"
    bullet = f"✏️ <b>«{desc}»</b>{date_tag} — {'; '.join(bullet_changes)}"

    await _send_or_coalesce(
        bot,
        chat_id,
        trip_id=new_expense.trip_id,
        actor_user_id=actor_user_id,
        actor_name=actor_name,
        silent=not is_foreign_admin_edit,
        is_foreign_admin=is_foreign_admin_edit,
        single_text=text,
        bullet_entry=bullet,
    )


async def notify_expense_deleted(
    bot: Bot | None,
    chat_id: int,
    *,
    actor_name: str,
    is_foreign_admin_delete: bool,
    expense: ExpenseRow,
    payer_name: str,
    actor_user_id: int | None = None,
    timezone_name: str | None = None,
) -> None:
    amt = html.escape(format_rubles(expense.amount_kopecks, nbsp=True))
    desc = html.escape(expense.description)
    payer = html.escape(payer_name)
    noun = "возврат" if expense.amount_kopecks < 0 else "трату"
    if timezone_name:
        dt = html.escape(format_short_dt(expense.spent_at, timezone_name))
        meta = f"<i>({dt}, {payer})</i>" if payer else f"<i>({dt})</i>"
    else:
        meta = f"<i>({payer})</i>"
    if is_foreign_admin_delete:
        text = (
            f"🛡 <b>Админ {html.escape(actor_name)}</b> удалил(а) {noun}:\n"
            f"🗑 <b>{amt}</b> · «{desc}» {meta}"
        )
    else:
        text = (
            f"🗑 <b>{html.escape(actor_name)}</b> удалил(а) {noun}:\n"
            f"<b>{amt}</b> · «{desc}» {meta}"
        )
    bullet = f"🗑 <b>{amt}</b> · «{desc}» {meta}"

    await _send_or_coalesce(
        bot,
        chat_id,
        trip_id=expense.trip_id,
        actor_user_id=actor_user_id,
        actor_name=actor_name,
        silent=not is_foreign_admin_delete,
        is_foreign_admin=is_foreign_admin_delete,
        single_text=text,
        bullet_entry=bullet,
    )


async def notify_member_change(
    bot: Bot | None,
    chat_id: int,
    *,
    text: str,
) -> None:
    await _send_standalone(bot, chat_id, text, silent=True)


async def notify_trip_created(
    bot: Bot | None,
    chat_id: int,
    *,
    actor_name: str,
    trip: Trip,
    copied_members_count: int = 0,
) -> None:
    copied_suffix = (
        f" (скопировано участников: {copied_members_count})"
        if copied_members_count > 0
        else ""
    )
    text = (
        f"🧳 <b>{html.escape(actor_name)}</b> создал(а) поездку "
        f"<b>«{html.escape(trip.name)}»</b> в Mini App{copied_suffix}."
    )
    await _send_standalone(bot, chat_id, text, silent=True)


async def notify_trip_closed(
    bot: Bot | None,
    chat_id: int,
    *,
    actor_name: str,
    snapshot: TripSnapshot,
    calc: TripCalculation,
) -> None:
    text = (
        f"🏁 <b>{html.escape(actor_name)}</b> завершил(а) поездку в Mini App.\n\n"
        + format_status_text(snapshot, calc)
    )
    await _send_standalone(bot, chat_id, text, silent=False)


async def notify_trip_reopened(
    bot: Bot | None,
    chat_id: int,
    *,
    actor_name: str,
    trip: Trip,
) -> None:
    text = (
        f"🔄 <b>{html.escape(actor_name)}</b> вернул(а) поездку "
        f"<b>«{html.escape(trip.name)}»</b> из архива в активные."
    )
    await _send_standalone(bot, chat_id, text, silent=False)


async def notify_inactivity_reminder(
    bot: Bot | None,
    *,
    chat_id: int,
    group_id: int,
    trip_name: str,
    idle_days: int,
    needs_review_count: int,
    bot_username: str,
    mini_app_short_name: str,
) -> bool:
    lines = [
        f"⏰ Поездка <b>«{html.escape(trip_name)}»</b> без новых трат уже <b>{format_days_ru(idle_days)}</b>."
    ]
    if needs_review_count > 0:
        lines.append(f"👀 Трат с пометкой «Уточнить»: <b>{needs_review_count}</b>.")
    lines.append(
        "Если поездка уже закончилась, её можно завершить в Mini App или командой /end."
    )
    kb = mini_app_keyboard(
        bot_username=bot_username,
        short_name=mini_app_short_name,
        group_id=group_id,
    )
    msg_id = await _send_standalone(
        bot,
        chat_id,
        "\n".join(lines),
        silent=True,
        reply_markup=kb,
    )
    return msg_id is not None


def format_member_join_notice(display_name: str, persons_x100: int, start_mode: str) -> str:
    mode_str = "с начала поездки" if start_mode == "trip_start" else "с текущего момента"
    return (
        f"👋 <b>{html.escape(display_name)}</b> в поездке · "
        f"доля: <b>{html.escape(format_persons(persons_x100))}</b> <i>({mode_str})</i>"
    )

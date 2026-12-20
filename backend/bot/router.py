"""aiogram 3 router implementing all balans_bot v2 chat commands and callbacks."""

from __future__ import annotations

import html
import logging
import re
import time
from dataclasses import dataclass

from aiogram import Bot, F, Router
from aiogram.enums import ChatType, ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand,
    BotCommandScopeAllChatAdministrators,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
    BufferedInputFile,
    CallbackQuery,
    Message,
    ReactionTypeEmoji,
)

from backend.backup import BackupService
from backend.bot.keyboards import (
    build_direct_link,
    end_trip_confirm_keyboard,
    join_timing_keyboard,
    leave_trip_confirm_keyboard,
    mini_app_keyboard,
)
from backend.bot.permissions import ChatPermissionChecker, PermissionCheckError
from backend.calc import (
    SplitMode,
    TripCalculation,
    format_persons,
    format_rubles,
)
from backend.parsers import ParseError, parse_amount_kopecks, parse_persons_x100
from backend.report import render_balans_html
from backend.repository import (
    ConflictError,
    DomainValidationError,
    Group,
    NotFoundError,
    Trip,
    TripRepository,
    TripSnapshot,
)
from backend.settings import Settings

logger = logging.getLogger(__name__)

# Matches Latin /a and Cyrillic /а (optionally with @bot_username), on text or photo caption.
_ADD_CMD_RE = re.compile(
    r"^/(?:a|а)(?:@([a-zA-Z0-9_]+))?(?:\s+([\s\S]*))?$",
    re.IGNORECASE,
)
_TRAILING_QUESTION_RE = re.compile(r"\s*\?+$")


_END_REVIEW_PREVIEW_MAX_LEN = 120


def _truncate_preview(text: str, max_len: int = _END_REVIEW_PREVIEW_MAX_LEN) -> str:
    single_line = " ".join(text.split())
    if len(single_line) <= max_len:
        return single_line
    return single_line[: max_len - 1].rstrip() + "…"


def _format_end_prompt(
    ctx: BotContext,
    group_id: int,
    snapshot: TripSnapshot,
    calc: TripCalculation,
    initiator_user_id: int,
) -> tuple[str, object]:
    active = snapshot.trip
    review_expenses = [e for e in snapshot.expenses if e.needs_review]
    lines = [
        f"🏁 Завершить поездку <b>«{html.escape(active.name)}»</b>?",
        (
            f"💰 Потрачено: <b>{html.escape(format_rubles(calc.total_kopecks, nbsp=True))}</b> "
            f"· трат: <b>{len(snapshot.expenses)}</b>"
        ),
    ]
    if review_expenses:
        lines.append(f"\n⚠️ <b>Трат с пометкой «Уточнить»: {len(review_expenses)}</b>")
        for exp in review_expenses[:5]:
            lines.append(
                f"• {html.escape(_truncate_preview(exp.description))} — "
                f"<b>{html.escape(format_rubles(exp.amount_kopecks, nbsp=True))}</b>"
            )
        if len(review_expenses) > 5:
            lines.append(f"• …и ещё {len(review_expenses) - 5}")
        lines.append("<i>Рекомендуется сначала разобрать их в Mini App.</i>")

    lines.append("\n<i>После закрытия поездка перейдёт в архив (режим чтения).</i>")

    mini_app_url = (
        build_direct_link(
            ctx.bot_username,
            ctx.settings.mini_app_short_name,
            group_id,
        )
        if review_expenses
        else None
    )
    kb = end_trip_confirm_keyboard(
        active.id,
        initiator_user_id,
        confirm_text="Всё равно завершить" if review_expenses else "Завершить поездку",
        force_close=bool(review_expenses),
        mini_app_url=mini_app_url,
        mini_app_text="Разобрать в Mini App",
    )
    return "\n".join(lines), kb


def _parse_description_review(raw_description: str) -> tuple[str, bool]:
    """Extract trailing '?' review marker while preserving the note text."""
    text = raw_description.strip()
    if not text.endswith("?"):
        return text, False
    cleaned = _TRAILING_QUESTION_RE.sub("", text).strip()
    return (cleaned if cleaned else text), True


class StartTripStates(StatesGroup):
    waiting_name = State()


@dataclass
class BotContext:
    repo: TripRepository
    settings: Settings
    permissions: ChatPermissionChecker
    backup_service: BackupService | None = None
    bot_username: str = ""


def _is_group(message: Message) -> bool:
    return message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)


def _display_name_for_message(message: Message) -> str:
    if message.from_user is None:
        return "Участник"
    return message.from_user.full_name or message.from_user.first_name or f"User {message.from_user.id}"


def _is_anonymous_group_admin(message: Message) -> bool:
    return (
        message.sender_chat is not None
        and message.sender_chat.id == message.chat.id
    )


async def _ensure_admin(
    ctx: BotContext,
    bot: Bot,
    chat_id: int,
    user_id: int,
    *,
    is_anonymous_admin: bool = False,
) -> tuple[bool, str | None]:
    if is_anonymous_admin:
        return True, None
    try:
        allowed = await ctx.permissions.is_admin(bot, chat_id, user_id)
    except PermissionCheckError as exc:
        return False, str(exc)
    if not allowed:
        return False, "Эта команда доступна только администраторам группы."
    return True, None


def _parse_int(raw: str) -> int | None:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


async def _require_callback_trip_in_chat(
    ctx: BotContext,
    callback: CallbackQuery,
    trip_id: int,
) -> tuple[Group, Trip] | None:
    """Verify that callback.message belongs to a group owning `trip_id`."""
    if callback.message is None or not _is_group(callback.message):
        await callback.answer("Кнопка работает только в групповом чате.", show_alert=True)
        return None
    group = await ctx.repo.get_group_by_chat_id(callback.message.chat.id)
    if group is None:
        await callback.answer("Группа не найдена.", show_alert=True)
        return None
    trip = await ctx.repo.get_trip(trip_id)
    if trip is None or trip.group_id != group.id:
        await callback.answer("Поездка не принадлежит этой группе.", show_alert=True)
        return None
    return group, trip


def format_status_text(snapshot: TripSnapshot, calc: TripCalculation) -> str:
    """Format the Telegram HTML summary for /status and closed-trip recap."""
    trip = snapshot.trip
    ref_ts = (
        trip.end_at
        if trip.status == "closed" and trip.end_at is not None
        else int(time.time())
    )
    member_by_id = {m.id: m for m in snapshot.members}
    open_period_by_member = {
        p.trip_member_id: p.persons_x100
        for p in snapshot.periods
        if p.start_at <= ref_ts and (p.end_at is None or ref_ts < p.end_at)
    }

    trip_icon = "🏁" if trip.status == "closed" else "🧳"
    lines = [
        f"{trip_icon} <b>Поездка «{html.escape(trip.name)}»</b>",
        (
            f"💰 Потрачено: <b>{html.escape(format_rubles(calc.total_kopecks, nbsp=True))}</b> "
            f"· трат: <b>{len(snapshot.expenses)}</b>"
        ),
    ]
    review_count = sum(1 for e in snapshot.expenses if e.needs_review)
    if trip.status == "active" and review_count > 0:
        lines.append(f"👀 Требуют уточнения: <b>{review_count}</b>")

    if not snapshot.members:
        lines.append("\nУчастников пока нет — присоединяйтесь командой <code>/join &lt;доля&gt;</code>.")
        return "\n".join(lines)

    lines.append("\n<b>📊 Балансы:</b>")
    for m in snapshot.members:
        bal = calc.balances[m.id]
        active_persons = open_period_by_member.get(m.id)
        share_tag = (
            f" ({format_persons(active_persons)})"
            if active_persons is not None
            else " (вышел)"
        )
        if bal.balance_kopecks > 0:
            bal_icon = "🟢"
        elif bal.balance_kopecks < 0:
            bal_icon = "🔴"
        else:
            bal_icon = "⚪"
        lines.append(
            f"{bal_icon} {html.escape(m.display_name)}{html.escape(share_tag)}: "
            f"<b>{html.escape(format_rubles(bal.balance_kopecks, signed=True, nbsp=True))}</b>"
        )

    lines.append("\n<b>💸 Кто кому должен:</b>")
    if calc.transfers:
        for tr in calc.transfers:
            src = html.escape(member_by_id[tr.from_member_id].display_name)
            dst = html.escape(member_by_id[tr.to_member_id].display_name)
            amt_copy = html.escape(
                format_rubles(tr.amount_kopecks, with_currency=False).replace(" ", "")
            )
            lines.append(f"• {src} → {dst}: <code>{amt_copy}</code>\u00a0₽")
    else:
        lines.append("✅ Все расчёты сведены в ноль.")

    return "\n".join(lines)


def _match_add_command(text: str | None, bot_username: str) -> re.Match[str] | None:
    if not text:
        return None
    match = _ADD_CMD_RE.match(text.strip())
    if not match:
        return None
    mention = match.group(1)
    if mention and bot_username and mention.lower() != bot_username.lower():
        return None
    return match


GROUP_MEMBER_COMMANDS: tuple[BotCommand, ...] = (
    BotCommand(command="a", description="добавить трату: /a 3400 газ"),
    BotCommand(command="app", description="открыть Mini App"),
    BotCommand(command="status", description="текущие балансы и кто кому должен"),
    BotCommand(command="balans", description="подробный HTML-отчёт"),
    BotCommand(command="join", description="войти в поездку: /join 2"),
    BotCommand(command="leave", description="выйти из поездки"),
    BotCommand(command="help", description="справка по командам"),
)

GROUP_ADMIN_COMMANDS: tuple[BotCommand, ...] = (
    *GROUP_MEMBER_COMMANDS,
    BotCommand(command="start", description="начать новую поездку"),
    BotCommand(command="end", description="завершить текущую поездку"),
)

PRIVATE_COMMANDS: tuple[BotCommand, ...] = (
    BotCommand(command="app", description="открыть Mini App (выбор группы)"),
    BotCommand(command="help", description="справка по командам"),
    BotCommand(command="backup", description="создать бэкап БД (владельцу)"),
)


async def setup_bot_commands(bot: Bot) -> None:
    """Register Telegram '/' slash-command hints per chat scope (best-effort)."""
    scoped_lists = (
        (BotCommandScopeAllGroupChats(), list(GROUP_MEMBER_COMMANDS)),
        (BotCommandScopeAllChatAdministrators(), list(GROUP_ADMIN_COMMANDS)),
        (BotCommandScopeAllPrivateChats(), list(PRIVATE_COMMANDS)),
    )
    for scope, commands in scoped_lists:
        try:
            await bot.set_my_commands(commands=commands, scope=scope)
        except TelegramAPIError as exc:
            logger.warning("Failed to set bot commands for scope %s: %s", scope.type, exc)


def build_router(ctx: BotContext) -> Router:
    """Create and configure the main aiogram 3 router."""
    router = Router(name="balans_main")

    # ------------------------------------------------------------------
    # Group migration: group -> supergroup
    # ------------------------------------------------------------------

    @router.message(F.migrate_to_chat_id)
    async def on_migrate_to_supergroup(message: Message) -> None:
        new_chat_id = message.migrate_to_chat_id
        if new_chat_id is None:
            return
        try:
            migrated = await ctx.repo.migrate_group_chat_id(message.chat.id, new_chat_id)
            logger.info(
                "Migrated Telegram chat_id %s -> %s (group=%s)",
                message.chat.id,
                new_chat_id,
                migrated.id if migrated else None,
            )
        except ConflictError as exc:
            logger.error("Chat migration conflict %s -> %s: %s", message.chat.id, new_chat_id, exc)

    # ------------------------------------------------------------------
    # /help and /cancel
    # ------------------------------------------------------------------

    @router.message(Command("help"))
    async def cmd_help(message: Message) -> None:
        text = (
            "<b>💰 balans_bot — общие расходы в поездках</b>\n\n"
            "<b>➕ Добавить трату (основная команда):</b>\n"
            "<code>/a &lt;сумма&gt; &lt;описание&gt;</code> <i>(работает и русская <code>/а</code>)</i>\n"
            "• <code>/a 3400 газ</code> — обычная трата\n"
            "• <code>/a 1200+350 шашлык</code> — сумма, <code>5664,50</code> или <code>5664р</code>\n"
            "• <code>/a -2000 возврат залога</code> — возврат (уменьшает общую сумму)\n"
            "• <code>/a 2500 алкоголь ?</code> — пометка «Уточнить» 👀\n"
            "• Подпись к фото чека с <code>/a ...</code> сохранит фото\n\n"
            "<b>📊 Отчёты и Mini App:</b>\n"
            "/app — открыть Mini App (правки, чеки, настройки)\n"
            "/status — текущие балансы и кто кому должен\n"
            "/balans — подробный HTML-отчёт\n\n"
            "<b>👥 Участие в поездке:</b>\n"
            "/join &lt;доля&gt; — войти (пример: <code>/join 2</code> или <code>/join 2.5</code>)\n"
            "/leave — выйти из поездки\n\n"
            "<b>⚙️ Администратору:</b>\n"
            "/start [название] — начать новую поездку\n"
            "/end — завершить поездку"
        )
        await message.answer(text, parse_mode=ParseMode.HTML)

    @router.message(Command("cancel"), StateFilter("*"))
    async def cmd_cancel(message: Message, state: FSMContext) -> None:
        current = await state.get_state()
        if current is None:
            return
        await state.clear()
        await message.answer("Действие отменено.")

    # ------------------------------------------------------------------
    # /backup (private chat from BACKUP_CHAT_ID only)
    # ------------------------------------------------------------------

    @router.message(Command("backup"), F.chat.type == ChatType.PRIVATE)
    async def cmd_backup(message: Message) -> None:
        if (
            ctx.settings.backup_chat_id is None
            or message.chat.id != ctx.settings.backup_chat_id
        ):
            await message.answer("Команда /backup доступна только владельцу бэкапов.")
            return

        if ctx.backup_service is None:
            await message.answer("Сервис бэкапов не инициализирован.")
            return

        await message.answer("Создаю резервную копию БД...")
        try:
            result = await ctx.backup_service.run_backup(reason="manual")
        except Exception as exc:
            logger.exception("Manual backup failed")
            await message.answer(f"Ошибка создания бэкапа: {html.escape(str(exc))}")
            return

        if result.sink_errors:
            await message.answer(
                "Локальный бэкап создан, но возникла ошибка отправки:\n"
                + "\n".join(result.sink_errors)
            )

    # ------------------------------------------------------------------
    # /start [name]
    # ------------------------------------------------------------------

    @router.message(Command("start"))
    async def cmd_start(message: Message, bot: Bot, state: FSMContext) -> None:
        if not _is_group(message):
            await message.answer(
                "Добавьте меня в групповой чат, отключите Privacy Mode (или выдайте права админа) "
                "и запустите /start там. Подробнее: /help"
            )
            return

        if message.from_user is None:
            return

        allowed, err = await _ensure_admin(
            ctx,
            bot,
            message.chat.id,
            message.from_user.id,
            is_anonymous_admin=_is_anonymous_group_admin(message),
        )
        if not allowed:
            await message.answer(err or "Недостаточно прав.")
            return

        group = await ctx.repo.ensure_group(message.chat.id, message.chat.title or "")
        active = await ctx.repo.get_active_trip(group.id)
        if active is not None:
            await message.answer(
                f"⚠️ Сначала завершите активную поездку <b>«{html.escape(active.name)}»</b> командой /end.",
                parse_mode=ParseMode.HTML,
            )
            return

        parts = (message.text or "").split(maxsplit=1)
        if len(parts) == 2 and parts[1].strip():
            trip_name = parts[1].strip()
            try:
                trip = await ctx.repo.create_trip(
                    group_id=group.id,
                    name=trip_name,
                    created_by_user_id=message.from_user.id,
                )
            except (ConflictError, DomainValidationError) as exc:
                await message.answer(str(exc))
                return
            await state.clear()
            await message.answer(
                f"🧳 Поездка <b>«{html.escape(trip.name)}»</b> создана!\n"
                "Присоединяйтесь командой <code>/join &lt;доля&gt;</code> (например, <code>/join 2</code>).",
                parse_mode=ParseMode.HTML,
            )
            return

        await state.set_state(StartTripStates.waiting_name)
        await message.answer("✏️ Введите название новой поездки (или /cancel для отмены):")

    @router.message(StartTripStates.waiting_name, F.text)
    async def on_trip_name_input(message: Message, bot: Bot, state: FSMContext) -> None:
        if not _is_group(message) or message.from_user is None or not message.text:
            return
        text = message.text.strip()
        if text.startswith("/"):
            return

        allowed, err = await _ensure_admin(
            ctx,
            bot,
            message.chat.id,
            message.from_user.id,
            is_anonymous_admin=_is_anonymous_group_admin(message),
        )
        if not allowed:
            await state.clear()
            await message.answer(err or "Недостаточно прав.")
            return

        group = await ctx.repo.ensure_group(message.chat.id, message.chat.title or "")
        try:
            trip = await ctx.repo.create_trip(
                group_id=group.id,
                name=text,
                created_by_user_id=message.from_user.id,
            )
        except (ConflictError, DomainValidationError) as exc:
            await message.answer(str(exc))
            await state.clear()
            return

        await state.clear()
        await message.answer(
            f"🧳 Поездка <b>«{html.escape(trip.name)}»</b> создана!\n"
            "Присоединяйтесь командой <code>/join &lt;доля&gt;</code> (например, <code>/join 2</code>).",
            parse_mode=ParseMode.HTML,
        )

    # ------------------------------------------------------------------
    # /end (with inline confirmation)
    # ------------------------------------------------------------------

    @router.message(Command("end"))
    async def cmd_end(message: Message, bot: Bot) -> None:
        if not _is_group(message) or message.from_user is None:
            await message.answer("Команда работает только в групповом чате.")
            return

        allowed, err = await _ensure_admin(
            ctx,
            bot,
            message.chat.id,
            message.from_user.id,
            is_anonymous_admin=_is_anonymous_group_admin(message),
        )
        if not allowed:
            await message.answer(err or "Недостаточно прав.")
            return

        group = await ctx.repo.ensure_group(message.chat.id, message.chat.title or "")
        active = await ctx.repo.get_active_trip(group.id)
        if active is None:
            await message.answer("Активных поездок нет.")
            return

        snapshot, calc = await ctx.repo.calculate_trip_by_id(active.id)
        prompt_text, prompt_kb = _format_end_prompt(
            ctx, group.id, snapshot, calc, message.from_user.id
        )
        await message.answer(
            prompt_text,
            parse_mode=ParseMode.HTML,
            reply_markup=prompt_kb,
        )

    @router.callback_query(F.data.startswith(("end_ok:", "end_force:")))
    async def cb_end_ok(callback: CallbackQuery, bot: Bot) -> None:
        if callback.message is None or callback.data is None:
            return
        parts = callback.data.split(":")
        action = parts[0] if len(parts) == 3 else None
        trip_id = _parse_int(parts[1]) if len(parts) == 3 else None
        if action not in ("end_ok", "end_force") or trip_id is None:
            await callback.answer("Некорректные данные кнопки.", show_alert=True)
            return

        resolved = await _require_callback_trip_in_chat(ctx, callback, trip_id)
        if resolved is None:
            return
        group, _ = resolved

        allowed, err = await _ensure_admin(
            ctx, bot, group.telegram_chat_id, callback.from_user.id
        )
        if not allowed:
            await callback.answer(
                err or "Только администратор может завершить поездку.", show_alert=True
            )
            return

        try:
            closed = await ctx.repo.close_trip(trip_id, force=(action == "end_force"))
        except ConflictError:
            snapshot, calc = await ctx.repo.calculate_trip_by_id(trip_id)
            prompt_text, prompt_kb = _format_end_prompt(
                ctx, group.id, snapshot, calc, callback.from_user.id
            )
            await callback.message.edit_text(
                prompt_text,
                parse_mode=ParseMode.HTML,
                reply_markup=prompt_kb,
            )
            await callback.answer(
                "Появились траты с пометкой «Уточнить». Подтвердите закрытие повторно.",
                show_alert=True,
            )
            return
        except (NotFoundError, DomainValidationError) as exc:
            await callback.answer(str(exc), show_alert=True)
            return

        snapshot, calc = await ctx.repo.calculate_trip_by_id(closed.id)
        summary = "🏁 <b>Поездка завершена и перенесена в архив.</b>\n\n" + format_status_text(snapshot, calc)
        await callback.message.edit_text(summary, parse_mode=ParseMode.HTML)
        await callback.answer("Поездка завершена")

    @router.callback_query(F.data.startswith("end_cancel:"))
    async def cb_end_cancel(callback: CallbackQuery, bot: Bot) -> None:
        if callback.message is None or callback.data is None:
            return
        parts = callback.data.split(":")
        initiator_id = _parse_int(parts[1]) if len(parts) == 2 else None
        if initiator_id is None:
            await callback.answer("Некорректные данные кнопки.", show_alert=True)
            return
        if callback.from_user.id != initiator_id:
            allowed, _ = await _ensure_admin(
                ctx, bot, callback.message.chat.id, callback.from_user.id
            )
            if not allowed:
                await callback.answer("Отменить может инициатор или админ.", show_alert=True)
                return
        await callback.message.edit_text("Завершение поездки отменено.")
        await callback.answer()

    # ------------------------------------------------------------------
    # /join <persons> (with inline start-time choice when expenses exist)
    # ------------------------------------------------------------------

    @router.message(Command("join"))
    async def cmd_join(message: Message) -> None:
        if not _is_group(message) or message.from_user is None:
            await message.answer("Команда работает только в групповом чате.")
            return

        group = await ctx.repo.ensure_group(message.chat.id, message.chat.title or "")
        active = await ctx.repo.get_active_trip(group.id)
        if active is None:
            await message.answer("Активных поездок нет.")
            return

        current_period = await ctx.repo.get_active_period_for_user(active.id, message.from_user.id)
        if current_period is not None:
            await message.answer(
                f"ℹ️ Вы уже участвуете в поездке <b>«{html.escape(active.name)}»</b> "
                f"(доля: <b>{format_persons(current_period.persons_x100)}</b>).",
                parse_mode=ParseMode.HTML,
            )
            return

        parts = (message.text or "").split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            await message.answer(
                "ℹ️ Укажите долю участников, например: <code>/join 2</code> или <code>/join 2.5</code>.",
                parse_mode=ParseMode.HTML,
            )
            return

        try:
            persons_x100 = parse_persons_x100(parts[1])
        except ParseError as exc:
            await message.answer(f"❌ Ошибка: {exc}")
            return

        prior_periods = await ctx.repo.get_member_periods(active.id, message.from_user.id)
        expense_count = await ctx.repo.count_active_expenses(active.id)

        if not prior_periods and expense_count > 0:
            await message.answer(
                f"👥 В поездке <b>«{html.escape(active.name)}»</b> уже есть траты (<b>{expense_count}</b>).\n"
                f"С какого момента считать ваше участие (доля <b>{format_persons(persons_x100)}</b>)?",
                parse_mode=ParseMode.HTML,
                reply_markup=join_timing_keyboard(active.id, message.from_user.id, persons_x100),
            )
            return

        if prior_periods:
            last_end = max(p.end_at or 0 for p in prior_periods)
            start_at = max(int(time.time()), last_end)
        else:
            start_at = active.start_at

        try:
            member, _ = await ctx.repo.join_trip(
                trip_id=active.id,
                user_id=message.from_user.id,
                display_name=_display_name_for_message(message),
                persons_x100=persons_x100,
                start_at=start_at,
            )
        except (ConflictError, DomainValidationError) as exc:
            await message.answer(str(exc))
            return

        await message.answer(
            f"👋 <b>{html.escape(member.display_name)}</b> в поездке "
            f"<b>«{html.escape(active.name)}»</b> · доля: <b>{format_persons(persons_x100)}</b>",
            parse_mode=ParseMode.HTML,
        )

    @router.callback_query(F.data.startswith(("join_start:", "join_now:")))
    async def cb_join_timing(callback: CallbackQuery) -> None:
        if callback.message is None or callback.data is None:
            return
        parts = callback.data.split(":")
        if len(parts) != 4:
            await callback.answer("Некорректные данные кнопки.", show_alert=True)
            return
        action = parts[0]
        trip_id = _parse_int(parts[1])
        target_user_id = _parse_int(parts[2])
        persons_x100 = _parse_int(parts[3])
        if (
            trip_id is None
            or target_user_id is None
            or persons_x100 is None
            or persons_x100 <= 0
            or persons_x100 > 10_000
        ):
            await callback.answer("Некорректные данные кнопки.", show_alert=True)
            return

        if callback.from_user.id != target_user_id:
            await callback.answer("Эта кнопка предназначена другому участнику.", show_alert=True)
            return

        resolved = await _require_callback_trip_in_chat(ctx, callback, trip_id)
        if resolved is None:
            return
        _, trip = resolved
        if trip.status != "active":
            await callback.answer("Поездка уже неактивна.", show_alert=True)
            return

        start_at = trip.start_at if action == "join_start" else int(time.time())
        display_name = (
            callback.from_user.full_name
            or callback.from_user.first_name
            or f"User {callback.from_user.id}"
        )
        try:
            member, _ = await ctx.repo.join_trip(
                trip_id=trip_id,
                user_id=target_user_id,
                display_name=display_name,
                persons_x100=persons_x100,
                start_at=start_at,
            )
        except (ConflictError, DomainValidationError) as exc:
            await callback.answer(str(exc), show_alert=True)
            return

        mode_text = "с начала поездки" if action == "join_start" else "с текущего момента"
        await callback.message.edit_text(
            f"👋 <b>{html.escape(member.display_name)}</b> в поездке <b>«{html.escape(trip.name)}»</b> · "
            f"доля: <b>{format_persons(persons_x100)}</b> <i>({mode_text})</i>",
            parse_mode=ParseMode.HTML,
        )
        await callback.answer("Готово")

    @router.callback_query(F.data.startswith("join_cancel:"))
    async def cb_join_cancel(callback: CallbackQuery) -> None:
        if callback.message is None or callback.data is None:
            return
        parts = callback.data.split(":")
        target_user_id = _parse_int(parts[1]) if len(parts) == 2 else None
        if target_user_id is None:
            await callback.answer("Некорректные данные кнопки.", show_alert=True)
            return
        if callback.from_user.id != target_user_id:
            await callback.answer("Эта кнопка предназначена другому участнику.", show_alert=True)
            return
        await callback.message.edit_text("Присоединение отменено.")
        await callback.answer()

    # ------------------------------------------------------------------
    # /leave (with inline confirmation)
    # ------------------------------------------------------------------

    @router.message(Command("leave"))
    async def cmd_leave(message: Message) -> None:
        if not _is_group(message) or message.from_user is None:
            await message.answer("Команда работает только в групповом чате.")
            return

        group = await ctx.repo.ensure_group(message.chat.id, message.chat.title or "")
        active = await ctx.repo.get_active_trip(group.id)
        if active is None:
            await message.answer("Активных поездок нет.")
            return

        current_period = await ctx.repo.get_active_period_for_user(active.id, message.from_user.id)
        if current_period is None:
            await message.answer(
                f"ℹ️ Вы сейчас не участвуете в поездке <b>«{html.escape(active.name)}»</b>.",
                parse_mode=ParseMode.HTML,
            )
            return

        await message.answer(
            f"🚪 Выйти из поездки <b>«{html.escape(active.name)}»</b>?\n"
            "<i>Уже внесённые траты сохранятся, новые общие на вас начисляться не будут.</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=leave_trip_confirm_keyboard(active.id, message.from_user.id),
        )

    @router.callback_query(F.data.startswith("leave_ok:"))
    async def cb_leave_ok(callback: CallbackQuery) -> None:
        if callback.message is None or callback.data is None:
            return
        parts = callback.data.split(":")
        if len(parts) != 3:
            await callback.answer("Некорректные данные кнопки.", show_alert=True)
            return
        trip_id = _parse_int(parts[1])
        target_user_id = _parse_int(parts[2])
        if trip_id is None or target_user_id is None:
            await callback.answer("Некорректные данные кнопки.", show_alert=True)
            return

        if callback.from_user.id != target_user_id:
            await callback.answer("Эта кнопка предназначена другому участнику.", show_alert=True)
            return

        resolved = await _require_callback_trip_in_chat(ctx, callback, trip_id)
        if resolved is None:
            return

        try:
            await ctx.repo.leave_trip(trip_id=trip_id, user_id=target_user_id)
        except (NotFoundError, ConflictError, DomainValidationError) as exc:
            await callback.answer(str(exc), show_alert=True)
            return

        await callback.message.edit_text("🚪 Вы вышли из активной поездки.")
        await callback.answer("Готово")

    @router.callback_query(F.data.startswith("leave_cancel:"))
    async def cb_leave_cancel(callback: CallbackQuery) -> None:
        if callback.message is None or callback.data is None:
            return
        parts = callback.data.split(":")
        target_user_id = _parse_int(parts[1]) if len(parts) == 2 else None
        if target_user_id is None:
            await callback.answer("Некорректные данные кнопки.", show_alert=True)
            return
        if callback.from_user.id != target_user_id:
            await callback.answer("Эта кнопка предназначена другому участнику.", show_alert=True)
            return
        await callback.message.edit_text("Выход из поездки отменён.")
        await callback.answer()

    # ------------------------------------------------------------------
    # /status, /balans, /app
    # ------------------------------------------------------------------

    @router.message(Command("status"))
    async def cmd_status(message: Message) -> None:
        if not _is_group(message):
            await message.answer("Команда работает только в групповом чате.")
            return

        group = await ctx.repo.ensure_group(message.chat.id, message.chat.title or "")
        active = await ctx.repo.get_active_trip(group.id)
        if active is None:
            await message.answer("Активных поездок нет.")
            return

        snapshot, calc = await ctx.repo.calculate_trip_by_id(active.id)
        kb = mini_app_keyboard(
            bot_username=ctx.bot_username,
            short_name=ctx.settings.mini_app_short_name,
            group_id=group.id,
        )
        await message.answer(
            format_status_text(snapshot, calc),
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )

    @router.message(Command("balans"))
    async def cmd_balans(message: Message) -> None:
        if not _is_group(message):
            await message.answer("Команда работает только в групповом чате.")
            return

        group = await ctx.repo.ensure_group(message.chat.id, message.chat.title or "")
        active = await ctx.repo.get_active_trip(group.id)
        if active is None:
            await message.answer("Активных поездок нет.")
            return

        snapshot, calc = await ctx.repo.calculate_trip_by_id(active.id)
        if not snapshot.members:
            await message.answer("В поездке пока нет участников.")
            return

        html_doc = render_balans_html(snapshot, calc)
        file_obj = BufferedInputFile(
            file=html_doc.encode("utf-8"),
            filename="balans.html",
        )
        caption = (
            f"📊 Отчёт по поездке <b>«{html.escape(active.name)}»</b>\n"
            f"💰 Потрачено: <b>{html.escape(format_rubles(calc.total_kopecks, nbsp=True))}</b>"
        )
        await message.answer_document(
            document=file_obj,
            caption=caption,
            parse_mode=ParseMode.HTML,
        )

    @router.message(Command("app"))
    async def cmd_app(message: Message) -> None:
        if not _is_group(message):
            kb = mini_app_keyboard(
                bot_username=ctx.bot_username,
                short_name=ctx.settings.mini_app_short_name,
                group_id=None,
            )
            if kb is None:
                await message.answer("Mini App пока не настроен (проверьте MINI_APP_SHORT_NAME).")
                return
            await message.answer(
                "📱 <b>Mini App</b> — выберите нужную группу внутри приложения:",
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
            return

        group = await ctx.repo.ensure_group(message.chat.id, message.chat.title or "")
        kb = mini_app_keyboard(
            bot_username=ctx.bot_username,
            short_name=ctx.settings.mini_app_short_name,
            group_id=group.id,
        )
        if kb is None:
            await message.answer("Mini App пока не настроен (проверьте MINI_APP_SHORT_NAME).")
            return
        await message.answer(
            "📱 <b>Mini App</b> — правки трат, чеки, участники и архив:",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )

    # ------------------------------------------------------------------
    # /a and /а (text or photo caption) + edited message warning
    # ------------------------------------------------------------------

    @router.message(
        lambda m: _match_add_command(m.text or m.caption, ctx.bot_username) is not None
    )
    async def cmd_add_expense(message: Message, bot: Bot) -> None:
        if not _is_group(message) or message.from_user is None:
            await message.answer("Добавление трат работает в групповом чате.")
            return

        raw_text = message.text or message.caption or ""
        match = _match_add_command(raw_text, ctx.bot_username)
        if match is None:
            return

        rest = (match.group(2) or "").strip()
        parts = rest.split(maxsplit=1) if rest else []
        if len(parts) < 2 or not parts[1].strip():
            await message.reply(
                "ℹ️ Укажите сумму и описание:\n"
                "<code>/a 3400 газ</code> или <code>/а 1200+350 шашлык</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        amount_token = parts[0]
        description, needs_review = _parse_description_review(parts[1])
        try:
            amount_kopecks = parse_amount_kopecks(amount_token)
        except ParseError as exc:
            await message.reply(f"❌ Ошибка в сумме: {exc}")
            return

        group = await ctx.repo.ensure_group(message.chat.id, message.chat.title or "")
        active = await ctx.repo.get_active_trip(group.id)
        if active is None:
            await message.reply("⚠️ Активных поездок нет.")
            return

        member = await ctx.repo.get_member_by_user_id(active.id, message.from_user.id)
        if member is None:
            await message.reply(
                f"⚠️ Вы не участвуете в поездке <b>«{html.escape(active.name)}»</b>.\n"
                "Сначала войдите командой <code>/join &lt;доля&gt;</code>.",
                parse_mode=ParseMode.HTML,
            )
            return

        photo_file_id = message.photo[-1].file_id if message.photo else None
        msg_ts = (
            int(message.date.timestamp())
            if message.date is not None
            else int(time.time())
        )
        spent_at = max(msg_ts, active.start_at)

        try:
            await ctx.repo.create_expense(
                trip_id=active.id,
                payer_member_id=member.id,
                created_by_user_id=message.from_user.id,
                amount_kopecks=amount_kopecks,
                description=description,
                spent_at=spent_at,
                split_mode=SplitMode.BY_FAMILY_AUTO,
                source_message_id=message.message_id,
                source_chat_id=message.chat.id,
                receipt_photo_file_id=photo_file_id,
                needs_review=needs_review,
            )
        except DomainValidationError as exc:
            await message.reply(f"Не удалось сохранить трату: {exc}")
            return

        # Telegram reaction MUST NOT roll back the saved DB transaction.
        reaction_emoji = "👀" if needs_review else "👍"
        try:
            await bot.set_message_reaction(
                chat_id=message.chat.id,
                message_id=message.message_id,
                reaction=[ReactionTypeEmoji(emoji=reaction_emoji)],
            )
        except TelegramAPIError as exc:
            logger.warning(
                "Failed to set reaction on message_id=%s in chat_id=%s: %s",
                message.message_id,
                message.chat.id,
                exc,
            )

    @router.edited_message(
        lambda m: _match_add_command(m.text or m.caption, ctx.bot_username) is not None
    )
    async def on_edited_add_command(message: Message) -> None:
        if not _is_group(message):
            return

        group = await ctx.repo.get_group_by_chat_id(message.chat.id)
        expense_id: int | None = None
        if group is not None:
            active = await ctx.repo.get_active_trip(group.id)
            if active is not None:
                exp = await ctx.repo.get_expense_by_source_message(
                    active.id,
                    message.message_id,
                    source_chat_id=message.chat.id,
                )
                if exp is not None:
                    expense_id = exp.id

        kb = (
            mini_app_keyboard(
                bot_username=ctx.bot_username,
                short_name=ctx.settings.mini_app_short_name,
                group_id=group.id,
                expense_id=expense_id,
                text="Изменить в Mini App",
            )
            if group is not None
            else None
        )
        await message.reply(
            "ℹ️ Правки делайте в <b>Mini App</b> — отредактированные сообщения в чате не пересчитываются.",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )

    return router

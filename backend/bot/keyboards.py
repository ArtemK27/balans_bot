"""Inline keyboards and Telegram Mini App Direct Link helpers."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def build_direct_link(
    bot_username: str,
    short_name: str,
    group_id: int | None = None,
    *,
    expense_id: int | None = None,
) -> str | None:
    """Build a Telegram Mini App Direct Link URL (optionally with ?startapp=g_<group_id>[_e_<expense_id>])."""
    clean_bot = bot_username.strip().lstrip("@")
    clean_app = short_name.strip().strip("/")
    if not clean_bot or not clean_app:
        return None

    if group_id is None:
        return f"https://t.me/{clean_bot}/{clean_app}"

    param = f"g_{group_id}"
    if expense_id is not None:
        param = f"{param}_e_{expense_id}"
    return f"https://t.me/{clean_bot}/{clean_app}?startapp={param}"


def mini_app_keyboard(
    *,
    bot_username: str,
    short_name: str,
    group_id: int | None = None,
    expense_id: int | None = None,
    text: str = "Открыть Mini App",
) -> InlineKeyboardMarkup | None:
    url = build_direct_link(bot_username, short_name, group_id, expense_id=expense_id)
    if url is None:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=text, url=url)]]
    )


def end_trip_confirm_keyboard(
    trip_id: int,
    initiator_user_id: int,
    *,
    confirm_text: str = "Завершить поездку",
    force_close: bool = False,
    mini_app_url: str | None = None,
    mini_app_text: str = "Открыть Mini App",
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if mini_app_url:
        rows.append([InlineKeyboardButton(text=mini_app_text, url=mini_app_url)])
    callback_prefix = "end_force" if force_close else "end_ok"
    rows.append(
        [
            InlineKeyboardButton(
                text=confirm_text,
                callback_data=f"{callback_prefix}:{trip_id}:{initiator_user_id}",
            ),
            InlineKeyboardButton(
                text="Отмена",
                callback_data=f"end_cancel:{initiator_user_id}",
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def leave_trip_confirm_keyboard(trip_id: int, user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Выйти из поездки",
                    callback_data=f"leave_ok:{trip_id}:{user_id}",
                ),
                InlineKeyboardButton(
                    text="Отмена",
                    callback_data=f"leave_cancel:{user_id}",
                ),
            ]
        ]
    )


def join_timing_keyboard(
    trip_id: int, user_id: int, persons_x100: int
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="С начала поездки",
                    callback_data=f"join_start:{trip_id}:{user_id}:{persons_x100}",
                ),
                InlineKeyboardButton(
                    text="С текущего момента",
                    callback_data=f"join_now:{trip_id}:{user_id}:{persons_x100}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="Отмена",
                    callback_data=f"join_cancel:{user_id}",
                )
            ],
        ]
    )

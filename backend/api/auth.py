"""Telegram WebApp initData HMAC-SHA256 verification and group access authorization."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl

from aiogram import Bot
from fastapi import HTTPException, status

from backend.bot.permissions import ChatPermissionChecker, PermissionCheckError
from backend.repository import Group, TripRepository

MAX_AUTH_AGE_SECONDS = 24 * 60 * 60  # 24h window for long-open WebViews (AGENTS.md)
MAX_FUTURE_SKEW_SECONDS = 300
_START_PARAM_RE = re.compile(r"^g_(\d+)(?:_e_(\d+))?$")


@dataclass(frozen=True, slots=True)
class TelegramWebAppUser:
    user_id: int
    first_name: str
    last_name: str
    username: str | None
    auth_date: int
    start_param: str | None

    @property
    def display_name(self) -> str:
        full = f"{self.first_name} {self.last_name}".strip()
        return full or self.username or f"User {self.user_id}"


@dataclass(frozen=True, slots=True)
class GroupAuthContext:
    user: TelegramWebAppUser
    group: Group
    is_admin: bool


class InitDataError(ValueError):
    """Raised when Telegram WebApp initData fails cryptographic or freshness checks."""


def parse_start_param(start_param: str | None) -> tuple[int, int | None] | None:
    """Parse Direct Link startapp parameter `g_<group_id>` or `g_<group_id>_e_<expense_id>`."""
    if not start_param:
        return None
    match = _START_PARAM_RE.match(start_param.strip())
    if not match:
        return None
    group_id = int(match.group(1))
    expense_id = int(match.group(2)) if match.group(2) is not None else None
    return group_id, expense_id


def verify_init_data(
    raw_init_data: str,
    bot_token: str,
    *,
    now: int | None = None,
    max_age_seconds: int = MAX_AUTH_AGE_SECONDS,
) -> TelegramWebAppUser:
    """Verify Telegram WebApp initData signature (HMAC-SHA256) and 24h auth_date window."""
    if not raw_init_data or not raw_init_data.strip():
        raise InitDataError("Отсутствуют данные авторизации Telegram WebApp (initData)")
    if not bot_token:
        raise InitDataError("На сервере не настроен BOT_TOKEN для проверки initData")

    pairs = parse_qsl(raw_init_data, keep_blank_values=True)
    if not pairs:
        raise InitDataError("Пустая строка initData")

    data_map: dict[str, str] = {}
    received_hash: str | None = None
    for key, value in pairs:
        if key == "hash":
            received_hash = value
        else:
            data_map[key] = value

    if not received_hash:
        raise InitDataError("В initData отсутствует подпись hash")

    auth_date_raw = data_map.get("auth_date")
    if not auth_date_raw or not auth_date_raw.isdigit():
        raise InitDataError("В initData отсутствует корректный auth_date")
    auth_date = int(auth_date_raw)

    current_ts = int(time.time()) if now is None else now
    if auth_date > current_ts + MAX_FUTURE_SKEW_SECONDS:
        raise InitDataError("Некорректное время auth_date (в будущем)")
    if current_ts - auth_date > max_age_seconds:
        raise InitDataError("Сессия Mini App устарела (> 24 ч). Откройте приложение заново из чата.")

    data_check_string = "\n".join(
        f"{k}={data_map[k]}" for k in sorted(data_map.keys())
    )
    secret_key = hmac.new(
        b"WebAppData",
        bot_token.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    computed_hash = hmac.new(
        secret_key,
        data_check_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(computed_hash, received_hash.lower()):
        raise InitDataError("Неверная подпись Telegram WebApp initData")

    user_raw = data_map.get("user")
    if not user_raw:
        raise InitDataError("В initData отсутствуют данные пользователя")
    try:
        user_obj = json.loads(user_raw)
    except json.JSONDecodeError as exc:
        raise InitDataError("Некорректный JSON пользователя в initData") from exc

    if not isinstance(user_obj, dict) or not isinstance(user_obj.get("id"), int):
        raise InitDataError("В initData отсутствует целочисленный user.id")

    return TelegramWebAppUser(
        user_id=user_obj["id"],
        first_name=str(user_obj.get("first_name", "")),
        last_name=str(user_obj.get("last_name", "")),
        username=str(user_obj["username"]) if user_obj.get("username") else None,
        auth_date=auth_date,
        start_param=data_map.get("start_param"),
    )


def authenticate_init_data(
    *,
    raw_init_data: str | None,
    bot_token: str,
) -> TelegramWebAppUser:
    """Authenticate Telegram WebApp initData header without binding to a specific group."""
    if not raw_init_data:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Откройте Mini App через Telegram",
        )

    try:
        return verify_init_data(raw_init_data, bot_token)
    except InitDataError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc


async def authorize_group_member(
    *,
    raw_init_data: str | None,
    group_id: int,
    bot_token: str,
    bot: Bot | None,
    repo: TripRepository,
    permissions: ChatPermissionChecker,
    require_admin: bool = False,
) -> GroupAuthContext:
    """Authenticate initData and verify group membership (and optionally admin role)."""
    user = authenticate_init_data(raw_init_data=raw_init_data, bot_token=bot_token)

    group = await repo.get_group_by_id(group_id)
    if group is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Группа не найдена",
        )

    if bot is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Telegram-бот не активен — невозможно проверить членство в группе",
        )

    try:
        access = await permissions.get_access(bot, group.telegram_chat_id, user.user_id)
    except PermissionCheckError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    if not access.is_member:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Доступ разрешён только участникам этой Telegram-группы",
        )

    if require_admin and not access.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Это действие доступно только администраторам группы",
        )

    return GroupAuthContext(user=user, group=group, is_admin=access.is_admin)

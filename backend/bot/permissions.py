"""Group membership and admin permission checks with short TTL caching."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from aiogram import Bot
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramAPIError

logger = logging.getLogger(__name__)

_ADMIN_STATUSES = frozenset({ChatMemberStatus.CREATOR, ChatMemberStatus.ADMINISTRATOR})
_ACTIVE_MEMBER_STATUSES = frozenset(
    {
        ChatMemberStatus.CREATOR,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.MEMBER,
    }
)


@dataclass(frozen=True, slots=True)
class MemberAccess:
    status: ChatMemberStatus
    is_member: bool
    is_admin: bool


class PermissionCheckError(RuntimeError):
    """Raised when Telegram API cannot be reached to verify group permissions."""


class ChatPermissionChecker:
    """Checks Telegram group membership/admin status via getChatMember with short TTL cache."""

    def __init__(self, ttl_seconds: float = 60.0) -> None:
        self.ttl_seconds = ttl_seconds
        self._cache: dict[tuple[int, int], tuple[MemberAccess, float]] = {}

    async def get_access(self, bot: Bot, chat_id: int, user_id: int) -> MemberAccess:
        key = (chat_id, user_id)
        now = time.monotonic()
        cached = self._cache.get(key)
        if cached is not None and cached[1] > now:
            return cached[0]

        try:
            member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
        except TelegramAPIError as exc:
            logger.warning(
                "getChatMember failed for chat_id=%s user_id=%s: %s",
                chat_id,
                user_id,
                exc,
            )
            raise PermissionCheckError(
                "Не удалось проверить права в группе. Убедитесь, что бот состоит в чате."
            ) from exc

        status = ChatMemberStatus(member.status)
        if status == ChatMemberStatus.RESTRICTED:
            is_member = bool(getattr(member, "is_member", False))
        else:
            is_member = status in _ACTIVE_MEMBER_STATUSES

        access = MemberAccess(
            status=status,
            is_member=is_member,
            is_admin=status in _ADMIN_STATUSES,
        )
        self._cache[key] = (access, now + self.ttl_seconds)
        return access

    async def get_status(self, bot: Bot, chat_id: int, user_id: int) -> ChatMemberStatus:
        return (await self.get_access(bot, chat_id, user_id)).status

    async def is_admin(self, bot: Bot, chat_id: int, user_id: int) -> bool:
        return (await self.get_access(bot, chat_id, user_id)).is_admin

    async def is_member(self, bot: Bot, chat_id: int, user_id: int) -> bool:
        return (await self.get_access(bot, chat_id, user_id)).is_member

    def invalidate(self, chat_id: int, user_id: int) -> None:
        self._cache.pop((chat_id, user_id), None)

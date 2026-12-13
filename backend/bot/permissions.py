"""Group membership and admin permission checks with short TTL caching."""

from __future__ import annotations

import logging
import time

from aiogram import Bot
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramAPIError

logger = logging.getLogger(__name__)

_ADMIN_STATUSES = frozenset({ChatMemberStatus.CREATOR, ChatMemberStatus.ADMINISTRATOR})
_MEMBER_STATUSES = frozenset(
    {
        ChatMemberStatus.CREATOR,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.RESTRICTED,
    }
)


class PermissionCheckError(RuntimeError):
    """Raised when Telegram API cannot be reached to verify group permissions."""


class ChatPermissionChecker:
    """Checks Telegram group membership/admin status via getChatMember with short TTL cache."""

    def __init__(self, ttl_seconds: float = 60.0) -> None:
        self.ttl_seconds = ttl_seconds
        self._cache: dict[tuple[int, int], tuple[ChatMemberStatus, float]] = {}

    async def get_status(self, bot: Bot, chat_id: int, user_id: int) -> ChatMemberStatus:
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
        self._cache[key] = (status, now + self.ttl_seconds)
        return status

    async def is_admin(self, bot: Bot, chat_id: int, user_id: int) -> bool:
        status = await self.get_status(bot, chat_id, user_id)
        return status in _ADMIN_STATUSES

    async def is_member(self, bot: Bot, chat_id: int, user_id: int) -> bool:
        status = await self.get_status(bot, chat_id, user_id)
        return status in _MEMBER_STATUSES

    def invalidate(self, chat_id: int, user_id: int) -> None:
        self._cache.pop((chat_id, user_id), None)

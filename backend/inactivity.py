"""Background one-time silent inactivity reminders for idle active trips."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot

from backend.api.notify import notify_inactivity_reminder
from backend.repository import TripRepository

logger = logging.getLogger(__name__)

DEFAULT_CHECK_INTERVAL_SECONDS = 3600.0
STARTUP_DELAY_SECONDS = 60.0


async def check_and_send_inactivity_reminders(
    repo: TripRepository,
    bot: Bot | None,
    *,
    bot_username: str = "",
    mini_app_short_name: str = "app",
    now_ts: int | None = None,
) -> int:
    """Atomically claim all due idle trips and send one silent reminder to each group chat."""
    if bot is None:
        return 0

    candidate_trip_ids = await repo.list_due_inactivity_trip_ids(now_ts=now_ts)
    sent = 0
    for trip_id in candidate_trip_ids:
        item = await repo.claim_trip_inactivity_reminder(trip_id, now_ts=now_ts)
        if item is None:
            continue
        ok = await notify_inactivity_reminder(
            bot,
            chat_id=item.telegram_chat_id,
            group_id=item.group_id,
            trip_name=item.trip_name,
            idle_days=item.idle_days,
            needs_review_count=item.needs_review_count,
            bot_username=bot_username,
            mini_app_short_name=mini_app_short_name,
        )
        if ok:
            sent += 1
            logger.info(
                "Sent inactivity reminder for trip_id=%s chat_id=%s (idle_days=%d, needs_review=%d)",
                item.trip_id,
                item.telegram_chat_id,
                item.idle_days,
                item.needs_review_count,
            )
    return sent


async def inactivity_reminder_loop(
    repo: TripRepository,
    bot: Bot,
    *,
    bot_username: str = "",
    mini_app_short_name: str = "app",
    interval_seconds: float = DEFAULT_CHECK_INTERVAL_SECONDS,
    initial_delay_seconds: float = STARTUP_DELAY_SECONDS,
) -> None:
    """Periodically check for idle active trips and send one-time silent reminders."""
    if initial_delay_seconds > 0:
        await asyncio.sleep(initial_delay_seconds)

    while True:
        try:
            await check_and_send_inactivity_reminders(
                repo,
                bot,
                bot_username=bot_username,
                mini_app_short_name=mini_app_short_name,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Inactivity reminder check failed")
        await asyncio.sleep(interval_seconds)

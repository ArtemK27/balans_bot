"""FastAPI application entrypoint hosting /health, aiogram 3 polling, and daily backups."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from backend.backup import (
    BackupService,
    BackupSink,
    TelegramBackupSink,
    daily_backup_loop,
)
from backend.bot.permissions import ChatPermissionChecker
from backend.bot.router import BotContext, build_router
from backend.db import Database
from backend.repository import TripRepository
from backend.settings import Settings

logger = logging.getLogger(__name__)


@dataclass
class AppRuntime:
    settings: Settings
    db: Database
    repo: TripRepository
    backup_service: BackupService
    bot_enabled: bool = False
    bot: Bot | None = None
    dispatcher: Dispatcher | None = None
    polling_task: asyncio.Task[None] | None = None
    backup_task: asyncio.Task[None] | None = None


def create_app(
    settings: Settings | None = None,
    *,
    start_bot: bool = True,
    start_backup_scheduler: bool = True,
) -> FastAPI:
    """Create the FastAPI app with managed SQLite, aiogram polling, and backup lifespan."""
    cfg = settings or Settings.from_env()

    logging.basicConfig(
        level=getattr(logging, cfg.log_level, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = Database(db_path=cfg.db_path, migrations_dir=cfg.migrations_dir)
        await db.connect()
        repo = TripRepository(db, default_timezone=cfg.default_timezone)

        sinks: list[BackupSink] = []
        bot: Bot | None = None
        dp: Dispatcher | None = None
        polling_task: asyncio.Task[None] | None = None
        backup_task: asyncio.Task[None] | None = None
        bot_enabled = bool(start_bot and cfg.bot_token)

        if bot_enabled:
            bot = Bot(token=cfg.bot_token)
            if cfg.backup_chat_id is not None:
                sinks.append(TelegramBackupSink(bot=bot, chat_id=cfg.backup_chat_id))

        backup_service = BackupService(
            db_path=cfg.db_path,
            backup_dir=cfg.backup_dir,
            retention_days=cfg.backup_retention_days,
            sinks=sinks,
        )

        if bot_enabled and bot is not None:
            me = await bot.get_me()
            bot_username = me.username or ""
            dp = Dispatcher(storage=MemoryStorage())
            bot_ctx = BotContext(
                repo=repo,
                settings=cfg,
                permissions=ChatPermissionChecker(ttl_seconds=60.0),
                backup_service=backup_service,
                bot_username=bot_username,
            )
            dp.include_router(build_router(bot_ctx))
            polling_task = asyncio.create_task(
                dp.start_polling(
                    bot,
                    handle_signals=False,
                    allowed_updates=[
                        "message",
                        "edited_message",
                        "callback_query",
                    ],
                ),
                name="aiogram_polling",
            )
            logger.info("Started aiogram polling as @%s", bot_username)
        else:
            logger.warning("Bot polling is disabled (start_bot=%s, token_set=%s)", start_bot, bool(cfg.bot_token))

        if start_backup_scheduler:
            backup_task = asyncio.create_task(
                daily_backup_loop(
                    backup_service,
                    hour_utc=cfg.backup_hour_utc,
                    minute_utc=cfg.backup_minute_utc,
                ),
                name="daily_backup_loop",
            )

        app.state.runtime = AppRuntime(
            settings=cfg,
            db=db,
            repo=repo,
            backup_service=backup_service,
            bot_enabled=bot_enabled,
            bot=bot,
            dispatcher=dp,
            polling_task=polling_task,
            backup_task=backup_task,
        )

        try:
            yield
        finally:
            if backup_task is not None and not backup_task.done():
                backup_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await backup_task

            if dp is not None and polling_task is not None and not polling_task.done():
                with contextlib.suppress(RuntimeError):
                    await dp.stop_polling()
                try:
                    await asyncio.wait_for(polling_task, timeout=10.0)
                except TimeoutError:
                    polling_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await polling_task
                except Exception:
                    logger.exception("Polling task exited with error during shutdown")

            if bot is not None:
                await bot.session.close()

            await db.close()
            logger.info("Shutdown complete")

    app = FastAPI(title="balans_bot", version="2.0.0", lifespan=lifespan)

    @app.get("/health")
    async def health() -> JSONResponse:
        runtime: AppRuntime = app.state.runtime
        db_ok = await runtime.db.health_check()

        if runtime.bot_enabled:
            polling_ok = (
                runtime.polling_task is not None and not runtime.polling_task.done()
            )
        else:
            polling_ok = True

        healthy = db_ok and polling_ok
        payload = {
            "status": "ok" if healthy else "degraded",
            "db": db_ok,
            "bot_polling": polling_ok if runtime.bot_enabled else "disabled",
        }
        return JSONResponse(status_code=200 if healthy else 503, content=payload)

    return app


def get_asgi_app() -> FastAPI:
    """Factory used by uvicorn --factory backend.main:get_asgi_app."""
    return create_app()

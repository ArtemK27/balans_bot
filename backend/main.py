"""FastAPI application entrypoint hosting /health, REST API, SPA static files, aiogram 3 polling, and daily backups."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.api.routes import api_router
from backend.backup import (
    BackupService,
    BackupSink,
    TelegramBackupSink,
    daily_backup_loop,
)
from backend.bot.permissions import ChatPermissionChecker
from backend.bot.router import BotContext, build_router, setup_bot_commands
from backend.db import Database
from backend.inactivity import inactivity_reminder_loop
from backend.repository import TripRepository
from backend.settings import Settings

logger = logging.getLogger(__name__)


@dataclass
class AppRuntime:
    settings: Settings
    db: Database
    repo: TripRepository
    permissions: ChatPermissionChecker
    backup_service: BackupService
    bot_enabled: bool = False
    bot: Bot | None = None
    bot_username: str = ""
    dispatcher: Dispatcher | None = None
    polling_task: asyncio.Task[None] | None = None
    backup_task: asyncio.Task[None] | None = None
    inactivity_task: asyncio.Task[None] | None = None


def _resolve_frontend_dist() -> Path:
    env_dir = os.getenv("FRONTEND_DIST_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return Path(__file__).resolve().parent.parent / "frontend" / "dist"


def create_app(
    settings: Settings | None = None,
    *,
    start_bot: bool = True,
    start_backup_scheduler: bool = True,
    start_inactivity_scheduler: bool = True,
    frontend_dist_dir: Path | None = None,
) -> FastAPI:
    """Create the FastAPI app with managed SQLite, REST API, SPA, aiogram polling, and backups."""
    cfg = settings or Settings.from_env()
    dist_dir = frontend_dist_dir if frontend_dist_dir is not None else _resolve_frontend_dist()

    logging.basicConfig(
        level=getattr(logging, cfg.log_level, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if start_bot and not cfg.bot_token:
            raise RuntimeError(
                "BOT_TOKEN is required when start_bot=True (set BOT_TOKEN in .env)"
            )

        db = Database(db_path=cfg.db_path, migrations_dir=cfg.migrations_dir)
        bot: Bot | None = None
        bot_username = ""
        dp: Dispatcher | None = None
        polling_task: asyncio.Task[None] | None = None
        backup_task: asyncio.Task[None] | None = None
        inactivity_task: asyncio.Task[None] | None = None

        try:
            await db.connect()
            repo = TripRepository(
                db,
                default_timezone=cfg.default_timezone,
                default_inactivity_reminder_days=cfg.inactivity_reminder_days,
            )
            permissions = ChatPermissionChecker(ttl_seconds=60.0)

            sinks: list[BackupSink] = []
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
                await setup_bot_commands(bot)
                dp = Dispatcher(storage=MemoryStorage())
                bot_ctx = BotContext(
                    repo=repo,
                    settings=cfg,
                    permissions=permissions,
                    backup_service=backup_service,
                    bot_username=bot_username,
                )
                dp.include_router(build_router(bot_ctx))
                polling_task = asyncio.create_task(
                    dp.start_polling(
                        bot,
                        handle_signals=False,
                        handle_as_tasks=False,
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
                logger.warning(
                    "Bot polling is disabled (start_bot=%s, token_set=%s)",
                    start_bot,
                    bool(cfg.bot_token),
                )

            if start_backup_scheduler:
                backup_task = asyncio.create_task(
                    daily_backup_loop(
                        backup_service,
                        hour_utc=cfg.backup_hour_utc,
                        minute_utc=cfg.backup_minute_utc,
                    ),
                    name="daily_backup_loop",
                )

            if bot_enabled and bot is not None and start_inactivity_scheduler:
                inactivity_task = asyncio.create_task(
                    inactivity_reminder_loop(
                        repo,
                        bot,
                        bot_username=bot_username,
                        mini_app_short_name=cfg.mini_app_short_name,
                    ),
                    name="inactivity_reminder_loop",
                )

            app.state.runtime = AppRuntime(
                settings=cfg,
                db=db,
                repo=repo,
                permissions=permissions,
                backup_service=backup_service,
                bot_enabled=bot_enabled,
                bot=bot,
                bot_username=bot_username,
                dispatcher=dp,
                polling_task=polling_task,
                backup_task=backup_task,
                inactivity_task=inactivity_task,
            )

            yield
        finally:
            if inactivity_task is not None and not inactivity_task.done():
                inactivity_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await inactivity_task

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
    app.include_router(api_router)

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

    # Mount Mini App static assets and SPA fallback when built frontend exists.
    assets_dir = dist_dir / "assets"
    index_file = dist_dir / "index.html"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    if index_file.is_file():
        @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
        async def serve_spa_root() -> FileResponse:
            return FileResponse(
                index_file,
                headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
            )

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa_fallback(full_path: str) -> FileResponse:
            if full_path.startswith("api/") or full_path == "api" or full_path == "health":
                raise HTTPException(status_code=404, detail="Not found")
            candidate = (dist_dir / full_path).resolve()
            if (
                candidate.is_file()
                and dist_dir.resolve() in candidate.parents
            ):
                return FileResponse(candidate)
            return FileResponse(
                index_file,
                headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
            )

    return app


def get_asgi_app() -> FastAPI:
    """Factory used by uvicorn --factory backend.main:get_asgi_app."""
    return create_app()

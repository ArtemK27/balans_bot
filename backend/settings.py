"""Application settings loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True, slots=True)
class Settings:
    bot_token: str
    db_path: Path
    migrations_dir: Path
    backup_dir: Path
    backup_chat_id: int | None
    backup_retention_days: int
    backup_hour_utc: int
    backup_minute_utc: int
    mini_app_short_name: str
    mini_app_base_url: str
    default_timezone: str
    log_level: str
    host: str
    port: int
    inactivity_reminder_days: int = 5

    @classmethod
    def from_env(cls) -> Settings:
        project_root = Path(__file__).resolve().parent.parent

        bot_token = os.getenv("BOT_TOKEN", "").strip()
        db_path = Path(os.getenv("DB_PATH", str(project_root / "runtime" / "balans.db")))
        migrations_dir = Path(
            os.getenv("MIGRATIONS_DIR", str(project_root / "migrations"))
        )
        backup_dir = Path(os.getenv("BACKUP_DIR", str(project_root / "backups")))

        backup_chat_raw = os.getenv("BACKUP_CHAT_ID", "").strip()
        backup_chat_id = int(backup_chat_raw) if backup_chat_raw else None

        backup_retention_days = int(os.getenv("BACKUP_RETENTION_DAYS", "14"))
        backup_hour_utc = int(os.getenv("BACKUP_HOUR_UTC", "3"))
        backup_minute_utc = int(os.getenv("BACKUP_MINUTE_UTC", "0"))

        mini_app_short_name = os.getenv("MINI_APP_SHORT_NAME", "app").strip()
        mini_app_base_url = os.getenv(
            "MINI_APP_BASE_URL", "https://test.ak1976.duckdns.org"
        ).strip()

        default_timezone = os.getenv("DEFAULT_TIMEZONE", "Europe/Moscow").strip()
        try:
            ZoneInfo(default_timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Invalid DEFAULT_TIMEZONE: {default_timezone!r}") from exc

        inactivity_reminder_days = int(os.getenv("INACTIVITY_REMINDER_DAYS", "5"))
        if not (0 <= inactivity_reminder_days <= 365):
            raise ValueError(
                f"Invalid INACTIVITY_REMINDER_DAYS: {inactivity_reminder_days!r} (expected 0..365)"
            )

        log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper()
        host = os.getenv("HOST", "0.0.0.0").strip()
        port = int(os.getenv("PORT", "8000"))

        return cls(
            bot_token=bot_token,
            db_path=db_path,
            migrations_dir=migrations_dir,
            backup_dir=backup_dir,
            backup_chat_id=backup_chat_id,
            backup_retention_days=backup_retention_days,
            backup_hour_utc=backup_hour_utc,
            backup_minute_utc=backup_minute_utc,
            mini_app_short_name=mini_app_short_name,
            mini_app_base_url=mini_app_base_url,
            default_timezone=default_timezone,
            log_level=log_level,
            host=host,
            port=port,
            inactivity_reminder_days=inactivity_reminder_days,
        )

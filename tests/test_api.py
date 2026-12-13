"""Tests for FastAPI REST API, Telegram initData HMAC-SHA256 verification, RBAC, and notifications."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

import httpx
import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.methods import GetChatMember, SendMessage, TelegramMethod
from aiogram.types import (
    Chat,
    ChatMemberLeft,
    ChatMemberMember,
    ChatMemberOwner,
    Message,
    User,
)

from backend.api.auth import InitDataError, parse_start_param, verify_init_data
from backend.main import create_app
from backend.settings import Settings
from tests.conftest import MIGRATIONS_DIR

TEST_BOT_TOKEN = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"


def _build_init_data(
    *,
    user_id: int,
    first_name: str,
    bot_token: str = TEST_BOT_TOKEN,
    auth_date: int | None = None,
    start_param: str | None = None,
) -> str:
    params: dict[str, str] = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "user": json.dumps(
            {"id": user_id, "first_name": first_name, "username": f"u{user_id}"},
            separators=(",", ":"),
        ),
    }
    if start_param is not None:
        params["start_param"] = start_param

    data_check_string = "\n".join(f"{k}={params[k]}" for k in sorted(params.keys()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    params["hash"] = sig
    return urlencode(params)


class _ApiFakeSession(BaseSession):
    def __init__(self, *, admins: set[int], members: set[int]) -> None:
        super().__init__()
        self.admins = admins
        self.members = members
        self.sent_messages: list[SendMessage] = []

    async def close(self) -> None:
        return None

    async def stream_content(self, url: str, headers=None, timeout: int = 30, chunk_size: int = 65536, raise_for_status: bool = True):
        if False:
            yield b""

    async def make_request(self, bot: Bot, method: TelegramMethod, timeout: int | None = None):
        if isinstance(method, GetChatMember):
            u = User(id=method.user_id, is_bot=False, first_name=f"U{method.user_id}")
            if method.user_id in self.admins:
                return ChatMemberOwner(status=ChatMemberStatus.CREATOR, user=u, is_anonymous=False)
            if method.user_id in self.members:
                return ChatMemberMember(status=ChatMemberStatus.MEMBER, user=u)
            return ChatMemberLeft(status=ChatMemberStatus.LEFT, user=u)

        if isinstance(method, SendMessage):
            self.sent_messages.append(method)
            return Message(
                message_id=100 + len(self.sent_messages),
                date=datetime.now(UTC),
                chat=Chat(id=int(method.chat_id), type=ChatType.SUPERGROUP, title="G"),
                text=method.text,
            )

        return True


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        bot_token=TEST_BOT_TOKEN,
        db_path=tmp_path / "api_test.db",
        migrations_dir=MIGRATIONS_DIR,
        backup_dir=tmp_path / "backups",
        backup_chat_id=None,
        backup_retention_days=14,
        backup_hour_utc=3,
        backup_minute_utc=0,
        mini_app_short_name="balans_bot",
        mini_app_base_url="https://test.ak1976.duckdns.org",
        default_timezone="Europe/Moscow",
        log_level="INFO",
        host="127.0.0.1",
        port=8000,
    )


class TestInitDataAuth:
    def test_valid_init_data_and_start_param(self) -> None:
        raw = _build_init_data(user_id=101, first_name="Артём", start_param="g_5_e_42")
        user = verify_init_data(raw, TEST_BOT_TOKEN)
        assert user.user_id == 101
        assert user.display_name == "Артём"
        assert parse_start_param(user.start_param) == (5, 42)
        assert parse_start_param("g_12") == (12, None)
        assert parse_start_param("invalid") is None

    def test_tampered_signature_rejected(self) -> None:
        raw = _build_init_data(user_id=101, first_name="Артём")
        tampered = raw.replace("101", "999")
        with pytest.raises(InitDataError):
            verify_init_data(tampered, TEST_BOT_TOKEN)

    def test_expired_init_data_rejected_after_24h(self) -> None:
        old_ts = int(time.time()) - (24 * 3600 + 60)
        raw = _build_init_data(user_id=101, first_name="Артём", auth_date=old_ts)
        with pytest.raises(InitDataError):
            verify_init_data(raw, TEST_BOT_TOKEN)

    def test_23h_old_init_data_still_accepted(self) -> None:
        ts_23h = int(time.time()) - (23 * 3600)
        raw = _build_init_data(user_id=101, first_name="Артём", auth_date=ts_23h)
        user = verify_init_data(raw, TEST_BOT_TOKEN)
        assert user.user_id == 101


async def test_full_rest_api_rbac_idempotency_optimistic_lock_and_notifications(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings=settings, start_bot=False, start_backup_scheduler=False)

    session = _ApiFakeSession(admins={10}, members={10, 20})
    fake_bot = Bot(token=TEST_BOT_TOKEN, session=session)

    admin_hdr = {"X-Telegram-Init-Data": _build_init_data(user_id=10, first_name="Админ", start_param="g_1")}
    member_hdr = {"X-Telegram-Init-Data": _build_init_data(user_id=20, first_name="Участник")}
    outsider_hdr = {"X-Telegram-Init-Data": _build_init_data(user_id=999, first_name="Чужой")}

    async with app.router.lifespan_context(app):
        app.state.runtime.bot = fake_bot
        group = await app.state.runtime.repo.ensure_group(-100777, "Тестовая группа")

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Missing initData -> 401; outsider -> 403.
            assert (await client.get(f"/api/groups/{group.id}/bootstrap")).status_code == 401
            assert (
                await client.get(f"/api/groups/{group.id}/bootstrap", headers=outsider_hdr)
            ).status_code == 403

            # 2. Bootstrap works for admin and member.
            r_boot = await client.get(f"/api/groups/{group.id}/bootstrap", headers=admin_hdr)
            assert r_boot.status_code == 200
            assert r_boot.json()["viewer"]["is_admin"] is True
            assert r_boot.json()["active_trip_id"] is None

            # 3. Non-admin cannot create trip -> 403; admin creates trip -> 201 (quiet notification).
            r_forbid = await client.post(
                f"/api/groups/{group.id}/trips",
                headers=member_hdr,
                json={"name": "Алтай"},
            )
            assert r_forbid.status_code == 403

            r_trip = await client.post(
                f"/api/groups/{group.id}/trips",
                headers=admin_hdr,
                json={"name": "Алтай", "timezone": "Asia/Vladivostok"},
            )
            assert r_trip.status_code == 201
            trip_id = r_trip.json()["trip"]["id"]
            assert session.sent_messages[-1].disable_notification is True

            # 4. Admin and member join.
            r_j1 = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/join",
                headers=admin_hdr,
                json={"persons_x100": 200, "start_mode": "trip_start"},
            )
            assert r_j1.status_code == 200
            r_j2 = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/join",
                headers=member_hdr,
                json={"persons_x100": 250, "start_mode": "trip_start"},
            )
            assert r_j2.status_code == 200
            members_list = r_j2.json()["members"]
            m_admin_id = next(m["id"] for m in members_list if m["user_id"] == 10)
            m_member_id = next(m["id"] for m in members_list if m["user_id"] == 20)

            # 5. Member adds expense on behalf of admin ("внёс Участник за Админ") with idempotency_key.
            exp_payload = {
                "payer_member_id": m_admin_id,
                "amount_kopecks": 4500_00,
                "description": "Продукты",
                "split_mode": "by_family_auto",
                "shares": [],
                "idempotency_key": "idem-key-0001",
            }
            r_exp1 = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses",
                headers=member_hdr,
                json=exp_payload,
            )
            assert r_exp1.status_code == 201
            assert len(r_exp1.json()["expenses"]) == 1
            exp = r_exp1.json()["expenses"][0]
            assert "внёс(ла) за" in session.sent_messages[-1].text
            assert session.sent_messages[-1].disable_notification is True

            # Duplicate retry with same idempotency_key does NOT create a second expense or duplicate notification!
            msg_count_before = len(session.sent_messages)
            r_exp_dup = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses",
                headers=member_hdr,
                json=exp_payload,
            )
            assert r_exp_dup.status_code == 201
            assert len(r_exp_dup.json()["expenses"]) == 1
            assert len(session.sent_messages) == msg_count_before

            # 6. Admin edits member's expense -> loud notification (disable_notification=False) + version bumps to 2!
            r_upd = await client.patch(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses/{exp['id']}",
                headers=admin_hdr,
                json={
                    "expected_version": 1,
                    "payer_member_id": m_admin_id,
                    "amount_kopecks": 5000_00,
                    "description": "Продукты + вода",
                    "spent_at": exp["spent_at"],
                    "split_mode": "selected",
                    "shares": [
                        {"member_id": m_admin_id, "weight_x100": 100},
                        {"member_id": m_member_id, "weight_x100": 100},
                    ],
                },
            )
            assert r_upd.status_code == 200
            assert r_upd.json()["expenses"][0]["version"] == 2
            assert session.sent_messages[-1].disable_notification is False
            assert "Админ" in session.sent_messages[-1].text

            # 7. Stale optimistic lock version -> 409 Conflict!
            r_conflict = await client.patch(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses/{exp['id']}",
                headers=member_hdr,
                json={
                    "expected_version": 1,
                    "payer_member_id": m_admin_id,
                    "amount_kopecks": 4600_00,
                    "description": "Устаревшее",
                    "spent_at": exp["spent_at"],
                    "split_mode": "by_family_auto",
                    "shares": [],
                },
            )
            assert r_conflict.status_code == 409

            # 8. Admin creates own expense; regular member CANNOT edit or delete it -> 403!
            r_admin_exp = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses",
                headers=admin_hdr,
                json={
                    "payer_member_id": m_admin_id,
                    "amount_kopecks": 1000_00,
                    "description": "Бензин",
                    "split_mode": "by_family_auto",
                    "shares": [],
                    "idempotency_key": "idem-key-0002",
                },
            )
            admin_exp = r_admin_exp.json()["expenses"][0]
            r_del_forbid = await client.delete(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses/{admin_exp['id']}",
                headers=member_hdr,
            )
            assert r_del_forbid.status_code == 403

            # 9. Admin renames member & checks HTML report endpoint.
            r_rename = await client.patch(
                f"/api/groups/{group.id}/trips/{trip_id}/members/{m_member_id}",
                headers=admin_hdr,
                json={"display_name": "Семья Ивановых"},
            )
            assert r_rename.status_code == 200
            assert any(m["display_name"] == "Семья Ивановых" for m in r_rename.json()["members"])

            r_html = await client.get(
                f"/api/groups/{group.id}/trips/{trip_id}/report.html",
                headers=member_hdr,
            )
            assert r_html.status_code == 200
            assert "Семья Ивановых" in r_html.text

            # 10. Admin closes trip -> loud notification + read-only archive.
            r_close = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/close",
                headers=admin_hdr,
            )
            assert r_close.status_code == 200
            assert r_close.json()["trip"]["status"] == "closed"
            assert session.sent_messages[-1].disable_notification is False


async def test_spa_static_serving_and_cache_control(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id='app'></div>", encoding="utf-8")
    (dist / "assets" / "app-abc123.js").write_text("console.log('ok');", encoding="utf-8")

    settings = _make_settings(tmp_path)
    app = create_app(
        settings=settings,
        start_bot=False,
        start_backup_scheduler=False,
        frontend_dist_dir=dist,
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_root = await client.get("/")
            assert r_root.status_code == 200
            assert "no-store" in r_root.headers.get("cache-control", "")
            assert "<div id='app'></div>" in r_root.text

            r_asset = await client.get("/assets/app-abc123.js")
            assert r_asset.status_code == 200
            assert "console.log('ok')" in r_asset.text

            r_missing_api = await client.get("/api/nonexistent")
            assert r_missing_api.status_code == 404


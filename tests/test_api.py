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
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import GetChat, GetChatMember, SendMessage, TelegramMethod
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

            # 8b. Refund (negative amount) create & update via REST API + zero rejected with 422.
            r_zero = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses",
                headers=member_hdr,
                json={
                    "payer_member_id": m_member_id,
                    "amount_kopecks": 0,
                    "description": "Ноль",
                    "split_mode": "by_family_auto",
                    "shares": [],
                    "idempotency_key": "idem-key-zero",
                },
            )
            assert r_zero.status_code == 422

            r_refund = await client.post(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses",
                headers=member_hdr,
                json={
                    "payer_member_id": m_member_id,
                    "amount_kopecks": -2000_00,
                    "description": "Возврат залога",
                    "split_mode": "by_family_auto",
                    "shares": [],
                    "idempotency_key": "idem-key-refund-1",
                },
            )
            assert r_refund.status_code == 201
            refund_exp = next(
                e for e in r_refund.json()["expenses"] if e["description"] == "Возврат залога"
            )
            assert refund_exp["amount_kopecks"] == -2000_00

            r_refund_upd = await client.patch(
                f"/api/groups/{group.id}/trips/{trip_id}/expenses/{refund_exp['id']}",
                headers=member_hdr,
                json={
                    "expected_version": 1,
                    "payer_member_id": m_member_id,
                    "amount_kopecks": -1500_00,
                    "description": "Возврат залога (уточн.)",
                    "spent_at": refund_exp["spent_at"],
                    "split_mode": "exact_amounts",
                    "shares": [
                        {"member_id": m_admin_id, "amount_kopecks": -500_00},
                        {"member_id": m_member_id, "amount_kopecks": -1000_00},
                    ],
                },
            )
            assert r_refund_upd.status_code == 200
            upd_refund = next(
                e for e in r_refund_upd.json()["expenses"] if e["id"] == refund_exp["id"]
            )
            assert upd_refund["amount_kopecks"] == -1500_00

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


class _MultiGroupFakeSession(BaseSession):
    def __init__(
        self,
        *,
        roles: dict[tuple[int, int], str],
        failing_chats: set[int] | None = None,
        chat_titles: dict[int, str] | None = None,
    ) -> None:
        super().__init__()
        self.roles = roles
        self.failing_chats = failing_chats or set()
        self.chat_titles = chat_titles or {}
        self.sent_messages: list[SendMessage] = []

    async def close(self) -> None:
        return None

    async def stream_content(
        self, url: str, headers=None, timeout: int = 30, chunk_size: int = 65536, raise_for_status: bool = True
    ):
        if False:
            yield b""

    async def make_request(self, bot: Bot, method: TelegramMethod, timeout: int | None = None):
        if isinstance(method, GetChatMember):
            cid = int(method.chat_id)
            if cid in self.failing_chats:
                raise TelegramBadRequest(method=method, message="chat not found")
            u = User(id=method.user_id, is_bot=False, first_name=f"U{method.user_id}")
            role = self.roles.get((cid, method.user_id), "left")
            if role == "admin":
                return ChatMemberOwner(status=ChatMemberStatus.CREATOR, user=u, is_anonymous=False)
            if role == "member":
                return ChatMemberMember(status=ChatMemberStatus.MEMBER, user=u)
            return ChatMemberLeft(status=ChatMemberStatus.LEFT, user=u)

        if isinstance(method, GetChat):
            cid = int(method.chat_id)
            return Chat(
                id=cid,
                type=ChatType.SUPERGROUP,
                title=self.chat_titles.get(cid, ""),
            )

        if isinstance(method, SendMessage):
            self.sent_messages.append(method)
            return Message(
                message_id=200 + len(self.sent_messages),
                date=datetime.now(UTC),
                chat=Chat(id=int(method.chat_id), type=ChatType.SUPERGROUP, title="G"),
                text=method.text,
            )

        return True


async def test_my_groups_endpoint_filters_membership_handles_errors_and_reopens_independently(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings=settings, start_bot=False, start_backup_scheduler=False)

    async with app.router.lifespan_context(app):
        session = _MultiGroupFakeSession(
            roles={
                (-1001, 10): "admin",
                (-1002, 10): "member",
                (-1002, 20): "admin",
                (-1003, 10): "left",
            },
            failing_chats={-1004},
            chat_titles={-1002: "Холдоми (из Telegram)"},
        )
        bot = Bot(token=TEST_BOT_TOKEN, session=session)
        app.state.runtime.bot = bot

        repo = app.state.runtime.repo
        g1 = await repo.ensure_group(-1001, "Основная группа")
        g2 = await repo.ensure_group(-1002, "")  # simulates migrated v1 group with empty title
        await repo.ensure_group(-1003, "Чужая группа")
        await repo.ensure_group(-1004, "Удалённый чат")

        # Group 1 has an active trip; Group 2 has only a closed archived trip.
        await repo.create_trip(
            group_id=g1.id, name="Арсеньев 2026", created_by_user_id=10, start_at=2000
        )
        t2 = await repo.create_trip(
            group_id=g2.id, name="Холдоми 2025", created_by_user_id=20, start_at=1000
        )
        await repo.close_trip(t2.id, end_at=1500)

        u10_hdr = {"X-Telegram-Init-Data": _build_init_data(user_id=10, first_name="Артём")}
        u20_hdr = {"X-Telegram-Init-Data": _build_init_data(user_id=20, first_name="Дмитрий")}

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Missing / invalid initData -> 401
            assert (await client.get("/api/me/groups")).status_code == 401
            assert (
                await client.get("/api/me/groups", headers={"X-Telegram-Init-Data": "bad"})
            ).status_code == 401

            # User 10 sees only g1 (active, admin) and g2 (archived, member, backfilled title);
            # g3 (not member) and g4 (failing getChatMember) are excluded cleanly.
            r_me = await client.get("/api/me/groups", headers=u10_hdr)
            assert r_me.status_code == 200
            body = r_me.json()
            assert body["user_id"] == 10
            groups = body["groups"]
            assert [g["id"] for g in groups] == [g1.id, g2.id]
            assert groups[0]["title"] == "Основная группа"
            assert groups[0]["is_admin"] is True
            assert groups[0]["active_trip_name"] == "Арсеньев 2026"
            assert groups[0]["trips_count"] == 1

            assert groups[1]["title"] == "Холдоми (из Telegram)"
            assert groups[1]["is_admin"] is False
            assert groups[1]["active_trip_id"] is None
            assert groups[1]["trips_count"] == 1

            # Title was persisted into SQLite for future requests.
            g2_refreshed = await repo.get_group_by_id(g2.id)
            assert g2_refreshed is not None and g2_refreshed.title == "Холдоми (из Telegram)"

            # Admin of Group 2 can reopen Group 2's archived trip while Group 1 stays active!
            r_reopen = await client.post(
                f"/api/groups/{g2.id}/trips/{t2.id}/reopen",
                headers=u20_hdr,
            )
            assert r_reopen.status_code == 200
            assert r_reopen.json()["trip"]["status"] == "active"
            assert (await repo.get_active_trip(g1.id)) is not None
            assert (await repo.get_active_trip(g2.id)) is not None


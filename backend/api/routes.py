"""FastAPI REST API router for balans_bot Telegram Mini App."""

from __future__ import annotations

import asyncio
import html
import io
import logging
import time

from aiogram.exceptions import TelegramAPIError
from fastapi import APIRouter, Header, HTTPException, Query, Request, Response, status

from backend.api.auth import (
    GroupAuthContext,
    authenticate_init_data,
    authorize_group_member,
    parse_start_param,
)
from backend.api.notify import (
    format_days_ru,
    format_member_join_notice,
    format_periods_summary,
    notify_expense_created,
    notify_expense_deleted,
    notify_expense_updated,
    notify_member_change,
    notify_trip_closed,
    notify_trip_created,
    notify_trip_reopened,
)
from backend.api.schemas import (
    AccessibleGroupDTO,
    BootstrapResponse,
    CreateExpenseRequest,
    CreateTripRequest,
    ExpenseDTO,
    ExpenseShareDTO,
    GroupDTO,
    JoinTripRequest,
    MemberDTO,
    MyGroupsResponse,
    PeriodDTO,
    TransferDTO,
    TripDetailResponse,
    TripSummaryDTO,
    UpdateExpenseRequest,
    UpdateMemberRequest,
    UpdateTripRequest,
    ViewerDTO,
)
from backend.bot.permissions import PermissionCheckError
from backend.calc import ExpenseShareInput
from backend.report import render_balans_html
from backend.repository import (
    ConflictError,
    DomainValidationError,
    NotFoundError,
    Trip,
    TripRepository,
)

logger = logging.getLogger(__name__)

api_router = APIRouter(prefix="/api", tags=["mini-app"])


def _trip_to_summary(trip: Trip) -> TripSummaryDTO:
    return TripSummaryDTO(
        id=trip.id,
        name=trip.name,
        status="active" if trip.status == "active" else "closed",
        timezone=trip.timezone,
        start_at=trip.start_at,
        end_at=trip.end_at,
        inactivity_reminder_days=trip.inactivity_reminder_days,
    )


def _map_repo_error(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, ConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, DomainValidationError):
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    raise exc


async def _auth(
    request: Request,
    group_id: int,
    x_telegram_init_data: str | None,
    *,
    require_admin: bool = False,
) -> GroupAuthContext:
    runtime = request.app.state.runtime
    return await authorize_group_member(
        raw_init_data=x_telegram_init_data,
        group_id=group_id,
        bot_token=runtime.settings.bot_token,
        bot=runtime.bot,
        repo=runtime.repo,
        permissions=runtime.permissions,
        require_admin=require_admin,
    )


async def _require_trip_in_group(
    repo: TripRepository, group_id: int, trip_id: int
) -> Trip:
    trip = await repo.get_trip(trip_id)
    if trip is None or trip.group_id != group_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Поездка не найдена в этой группе",
        )
    return trip


async def _build_trip_detail(
    repo: TripRepository,
    trip_id: int,
    auth_ctx: GroupAuthContext,
) -> TripDetailResponse:
    snapshot, calc = await repo.calculate_trip_by_id(trip_id)
    trip = snapshot.trip

    ref_ts = (
        trip.end_at
        if trip.status == "closed" and trip.end_at is not None
        else int(time.time())
    )
    periods_by_member: dict[int, list[PeriodDTO]] = {}
    current_persons_by_member: dict[int, int] = {}
    for p in snapshot.periods:
        periods_by_member.setdefault(p.trip_member_id, []).append(
            PeriodDTO(
                id=p.id,
                persons_x100=p.persons_x100,
                start_at=p.start_at,
                end_at=p.end_at,
            )
        )
        if p.start_at <= ref_ts and (p.end_at is None or ref_ts < p.end_at):
            current_persons_by_member[p.trip_member_id] = p.persons_x100

    member_by_id = {m.id: m for m in snapshot.members}
    member_by_user_id = {m.user_id: m for m in snapshot.members}

    viewer_member = member_by_user_id.get(auth_ctx.user.user_id)
    viewer_member_id = viewer_member.id if viewer_member is not None else None
    viewer_is_active = (
        viewer_member_id is not None and viewer_member_id in current_persons_by_member
    )

    members_dto: list[MemberDTO] = []
    for m in snapshot.members:
        bal = calc.balances[m.id]
        cur_p = current_persons_by_member.get(m.id)
        members_dto.append(
            MemberDTO(
                id=m.id,
                user_id=m.user_id,
                display_name=m.display_name,
                is_active=cur_p is not None,
                current_persons_x100=cur_p,
                periods_version=m.periods_version,
                periods=periods_by_member.get(m.id, []),
                paid_kopecks=bal.paid_kopecks,
                share_kopecks=bal.share_kopecks,
                balance_kopecks=bal.balance_kopecks,
            )
        )

    alloc_by_exp = {a.expense_id: a for a in calc.expense_allocations}
    expenses_dto: list[ExpenseDTO] = []
    for exp in reversed(snapshot.expenses):  # newest first for UI feed
        alloc = alloc_by_exp[exp.id]
        payer = member_by_id[exp.payer_member_id]
        creator = member_by_user_id.get(exp.created_by_user_id)
        creator_name = creator.display_name if creator is not None else f"User {exp.created_by_user_id}"
        can_edit = trip.status == "active" and (
            auth_ctx.is_admin or exp.created_by_user_id == auth_ctx.user.user_id
        )
        expenses_dto.append(
            ExpenseDTO(
                id=exp.id,
                trip_id=exp.trip_id,
                payer_member_id=exp.payer_member_id,
                payer_name=payer.display_name,
                created_by_user_id=exp.created_by_user_id,
                creator_name=creator_name,
                amount_kopecks=exp.amount_kopecks,
                description=exp.description,
                spent_at=exp.spent_at,
                split_mode=exp.split_mode,
                version=exp.version,
                shares=[
                    ExpenseShareDTO(
                        member_id=s.member_id,
                        weight_x100=s.weight_x100,
                        amount_kopecks=s.amount_kopecks,
                    )
                    for s in exp.shares
                ],
                allocations=alloc.allocations,
                weights_x100=alloc.weights_x100,
                has_receipt_photo=bool(exp.receipt_photo_file_id),
                can_edit=can_edit,
                needs_review=exp.needs_review,
            )
        )

    transfers_dto = [
        TransferDTO(
            from_member_id=t.from_member_id,
            from_name=member_by_id[t.from_member_id].display_name,
            to_member_id=t.to_member_id,
            to_name=member_by_id[t.to_member_id].display_name,
            amount_kopecks=t.amount_kopecks,
        )
        for t in calc.transfers
    ]

    return TripDetailResponse(
        trip=_trip_to_summary(trip),
        viewer_member_id=viewer_member_id,
        viewer_is_active=viewer_is_active,
        total_kopecks=calc.total_kopecks,
        members=members_dto,
        expenses=expenses_dto,
        transfers=transfers_dto,
    )


# ------------------------------------------------------------------
# Accessible groups (/api/me/groups) & Bootstrap / Trips
# ------------------------------------------------------------------


@api_router.get("/me/groups", response_model=MyGroupsResponse)
async def list_my_groups(
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
) -> MyGroupsResponse:
    runtime = request.app.state.runtime
    user = authenticate_init_data(
        raw_init_data=x_telegram_init_data,
        bot_token=runtime.settings.bot_token,
    )
    if runtime.bot is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Telegram-бот не активен — невозможно проверить членство в группах",
        )

    repo: TripRepository = runtime.repo
    candidates = await repo.list_groups_with_summary()
    sem = asyncio.Semaphore(8)

    async def _check_candidate(item: object) -> AccessibleGroupDTO | None:
        from backend.repository import GroupSummary

        assert isinstance(item, GroupSummary)
        async with sem:
            try:
                access = await runtime.permissions.get_access(
                    runtime.bot,
                    item.group.telegram_chat_id,
                    user.user_id,
                )
            except PermissionCheckError as exc:
                logger.warning(
                    "Skipping group_id=%s chat_id=%s in /me/groups: %s",
                    item.group.id,
                    item.group.telegram_chat_id,
                    exc,
                )
                return None

            if not access.is_member:
                return None

            title = item.group.title.strip()
            if not title:
                try:
                    chat_info = await runtime.bot.get_chat(item.group.telegram_chat_id)
                    fetched_title = (getattr(chat_info, "title", None) or "").strip()
                    if fetched_title:
                        title = fetched_title
                        await repo.ensure_group(item.group.telegram_chat_id, title)
                except (TelegramAPIError, AttributeError) as exc:
                    logger.debug(
                        "Could not backfill title for group_id=%s chat_id=%s: %s",
                        item.group.id,
                        item.group.telegram_chat_id,
                        exc,
                    )

            if not title:
                title = (
                    item.active_trip_name
                    or item.latest_trip_name
                    or f"Группа #{item.group.id}"
                )

            return AccessibleGroupDTO(
                id=item.group.id,
                title=title,
                default_timezone=item.group.default_timezone,
                is_admin=access.is_admin,
                active_trip_id=item.active_trip_id,
                active_trip_name=item.active_trip_name,
                trips_count=item.trips_count,
            )

    checked = await asyncio.gather(*(_check_candidate(c) for c in candidates))
    accessible = [item for item in checked if item is not None]

    return MyGroupsResponse(
        user_id=user.user_id,
        display_name=user.display_name,
        groups=accessible,
    )


@api_router.get("/groups/{group_id}/bootstrap", response_model=BootstrapResponse)
async def get_group_bootstrap(
    group_id: int,
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
) -> BootstrapResponse:
    auth_ctx = await _auth(request, group_id, x_telegram_init_data)
    repo: TripRepository = request.app.state.runtime.repo

    trips = await repo.list_trips(group_id)
    active = next((t for t in trips if t.status == "active"), None)

    initial_expense_id: int | None = None
    parsed = parse_start_param(auth_ctx.user.start_param)
    if parsed is not None and parsed[0] == group_id:
        initial_expense_id = parsed[1]

    group_title = auth_ctx.group.title.strip() or (
        active.name
        if active is not None
        else (trips[0].name if trips else f"Группа #{auth_ctx.group.id}")
    )

    return BootstrapResponse(
        group=GroupDTO(
            id=auth_ctx.group.id,
            title=group_title,
            default_timezone=auth_ctx.group.default_timezone,
        ),
        viewer=ViewerDTO(
            user_id=auth_ctx.user.user_id,
            display_name=auth_ctx.user.display_name,
            is_admin=auth_ctx.is_admin,
        ),
        active_trip_id=active.id if active is not None else None,
        initial_expense_id=initial_expense_id,
        trips=[_trip_to_summary(t) for t in trips],
    )


@api_router.get("/groups/{group_id}/trips/{trip_id}", response_model=TripDetailResponse)
async def get_trip_detail(
    group_id: int,
    trip_id: int,
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
) -> TripDetailResponse:
    auth_ctx = await _auth(request, group_id, x_telegram_init_data)
    repo: TripRepository = request.app.state.runtime.repo
    await _require_trip_in_group(repo, group_id, trip_id)
    return await _build_trip_detail(repo, trip_id, auth_ctx)


@api_router.post(
    "/groups/{group_id}/trips",
    response_model=TripDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_trip_api(
    group_id: int,
    payload: CreateTripRequest,
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
) -> TripDetailResponse:
    auth_ctx = await _auth(request, group_id, x_telegram_init_data, require_admin=True)
    runtime = request.app.state.runtime
    repo: TripRepository = runtime.repo

    try:
        trip = await repo.create_trip(
            group_id=group_id,
            name=payload.name,
            created_by_user_id=auth_ctx.user.user_id,
            timezone=payload.timezone,
            copy_from_trip_id=payload.copy_from_trip_id,
        )
    except (NotFoundError, ConflictError, DomainValidationError) as exc:
        raise _map_repo_error(exc) from exc

    detail = await _build_trip_detail(repo, trip.id, auth_ctx)
    await notify_trip_created(
        runtime.bot,
        auth_ctx.group.telegram_chat_id,
        actor_name=auth_ctx.user.display_name,
        trip=trip,
        copied_members_count=len(detail.members) if payload.copy_from_trip_id is not None else 0,
    )
    return detail


@api_router.patch("/groups/{group_id}/trips/{trip_id}", response_model=TripDetailResponse)
async def update_trip_api(
    group_id: int,
    trip_id: int,
    payload: UpdateTripRequest,
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
) -> TripDetailResponse:
    auth_ctx = await _auth(request, group_id, x_telegram_init_data, require_admin=True)
    runtime = request.app.state.runtime
    repo: TripRepository = runtime.repo
    before = await _require_trip_in_group(repo, group_id, trip_id)

    try:
        updated = await repo.update_trip(
            trip_id,
            name=payload.name,
            timezone=payload.timezone,
            inactivity_reminder_days=payload.inactivity_reminder_days,
        )
    except (NotFoundError, ConflictError, DomainValidationError) as exc:
        raise _map_repo_error(exc) from exc

    trip_changes: list[str] = []
    if before.name != updated.name:
        trip_changes.append(
            f"• название: «{html.escape(before.name)}» → <b>«{html.escape(updated.name)}»</b>"
        )
    if before.timezone != updated.timezone:
        trip_changes.append(
            f"• часовой пояс: <code>{html.escape(before.timezone)}</code> → "
            f"<code>{html.escape(updated.timezone)}</code>"
        )
    if before.inactivity_reminder_days != updated.inactivity_reminder_days:
        old_rem = (
            "выкл"
            if before.inactivity_reminder_days == 0
            else format_days_ru(before.inactivity_reminder_days)
        )
        new_rem = (
            "выкл"
            if updated.inactivity_reminder_days == 0
            else format_days_ru(updated.inactivity_reminder_days)
        )
        trip_changes.append(f"• напоминание о простое: {old_rem} → <b>{new_rem}</b>")

    if trip_changes:
        await notify_member_change(
            runtime.bot,
            auth_ctx.group.telegram_chat_id,
            text=(
                f"⚙️ <b>{html.escape(auth_ctx.user.display_name)}</b> обновил(а) настройки "
                f"поездки <b>«{html.escape(updated.name)}»</b>:\n"
                + "\n".join(trip_changes)
            ),
        )
    return await _build_trip_detail(repo, trip_id, auth_ctx)


@api_router.post("/groups/{group_id}/trips/{trip_id}/close", response_model=TripDetailResponse)
async def close_trip_api(
    group_id: int,
    trip_id: int,
    request: Request,
    force: bool = Query(default=False),
    x_telegram_init_data: str | None = Header(default=None),
) -> TripDetailResponse:
    auth_ctx = await _auth(request, group_id, x_telegram_init_data, require_admin=True)
    runtime = request.app.state.runtime
    repo: TripRepository = runtime.repo
    await _require_trip_in_group(repo, group_id, trip_id)

    try:
        await repo.close_trip(trip_id, force=force)
    except (NotFoundError, ConflictError, DomainValidationError) as exc:
        raise _map_repo_error(exc) from exc

    snapshot, calc = await repo.calculate_trip_by_id(trip_id)
    await notify_trip_closed(
        runtime.bot,
        auth_ctx.group.telegram_chat_id,
        actor_name=auth_ctx.user.display_name,
        snapshot=snapshot,
        calc=calc,
    )
    return await _build_trip_detail(repo, trip_id, auth_ctx)


@api_router.post(
    "/groups/{group_id}/trips/{trip_id}/reopen",
    response_model=TripDetailResponse,
)
async def reopen_trip_api(
    group_id: int,
    trip_id: int,
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
) -> TripDetailResponse:
    auth_ctx = await _auth(request, group_id, x_telegram_init_data, require_admin=True)
    runtime = request.app.state.runtime
    repo: TripRepository = runtime.repo
    await _require_trip_in_group(repo, group_id, trip_id)

    try:
        reopened = await repo.reopen_trip(trip_id)
    except (NotFoundError, ConflictError, DomainValidationError) as exc:
        raise _map_repo_error(exc) from exc

    await notify_trip_reopened(
        runtime.bot,
        auth_ctx.group.telegram_chat_id,
        actor_name=auth_ctx.user.display_name,
        trip=reopened,
    )
    return await _build_trip_detail(repo, trip_id, auth_ctx)


# ------------------------------------------------------------------
# Members & Periods
# ------------------------------------------------------------------


@api_router.post("/groups/{group_id}/trips/{trip_id}/join", response_model=TripDetailResponse)
async def join_trip_api(
    group_id: int,
    trip_id: int,
    payload: JoinTripRequest,
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
) -> TripDetailResponse:
    auth_ctx = await _auth(request, group_id, x_telegram_init_data)
    runtime = request.app.state.runtime
    repo: TripRepository = runtime.repo
    trip = await _require_trip_in_group(repo, group_id, trip_id)

    prior = await repo.get_member_periods(trip_id, auth_ctx.user.user_id)
    if prior:
        last_end = max(p.end_at or 0 for p in prior)
        start_at = max(int(time.time()), last_end)
        effective_mode = "now"
    else:
        start_at = trip.start_at if payload.start_mode == "trip_start" else int(time.time())
        effective_mode = payload.start_mode

    display_name = (payload.display_name or "").strip() or auth_ctx.user.display_name
    try:
        member, _ = await repo.join_trip(
            trip_id=trip_id,
            user_id=auth_ctx.user.user_id,
            display_name=display_name,
            persons_x100=payload.persons_x100,
            start_at=start_at,
        )
    except (NotFoundError, ConflictError, DomainValidationError) as exc:
        raise _map_repo_error(exc) from exc

    await notify_member_change(
        runtime.bot,
        auth_ctx.group.telegram_chat_id,
        text=format_member_join_notice(
            member.display_name, payload.persons_x100, effective_mode
        ),
    )
    return await _build_trip_detail(repo, trip_id, auth_ctx)


@api_router.post("/groups/{group_id}/trips/{trip_id}/leave", response_model=TripDetailResponse)
async def leave_trip_api(
    group_id: int,
    trip_id: int,
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
) -> TripDetailResponse:
    auth_ctx = await _auth(request, group_id, x_telegram_init_data)
    runtime = request.app.state.runtime
    repo: TripRepository = runtime.repo
    await _require_trip_in_group(repo, group_id, trip_id)

    member = await repo.get_member_by_user_id(trip_id, auth_ctx.user.user_id)
    try:
        await repo.leave_trip(trip_id=trip_id, user_id=auth_ctx.user.user_id)
    except (NotFoundError, ConflictError, DomainValidationError) as exc:
        raise _map_repo_error(exc) from exc

    name = member.display_name if member is not None else auth_ctx.user.display_name
    await notify_member_change(
        runtime.bot,
        auth_ctx.group.telegram_chat_id,
        text=f"🚪 <b>{html.escape(name)}</b> вышел(ла) из поездки.",
    )
    return await _build_trip_detail(repo, trip_id, auth_ctx)


@api_router.patch(
    "/groups/{group_id}/trips/{trip_id}/members/{member_id}",
    response_model=TripDetailResponse,
)
async def update_member_api(
    group_id: int,
    trip_id: int,
    member_id: int,
    payload: UpdateMemberRequest,
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
) -> TripDetailResponse:
    auth_ctx = await _auth(request, group_id, x_telegram_init_data, require_admin=True)
    runtime = request.app.state.runtime
    repo: TripRepository = runtime.repo
    trip = await _require_trip_in_group(repo, group_id, trip_id)

    snapshot_before = await repo.get_trip_snapshot(trip_id)
    old_member = next((m for m in snapshot_before.members if m.id == member_id), None)

    changes: list[str] = []
    updated_member_name = ""
    if payload.display_name is not None or payload.periods is not None:
        try:
            updated_member, updated_periods = await repo.update_member(
                trip_id=trip_id,
                trip_member_id=member_id,
                display_name=payload.display_name,
                periods=(
                    [(p.persons_x100, p.start_at, p.end_at) for p in payload.periods]
                    if payload.periods is not None
                    else None
                ),
                expected_periods_version=payload.expected_periods_version,
            )
        except (NotFoundError, ConflictError, DomainValidationError) as exc:
            raise _map_repo_error(exc) from exc

        updated_member_name = updated_member.display_name
        if payload.display_name is not None and (
            old_member is None or old_member.display_name != updated_member.display_name
        ):
            if old_member is not None:
                changes.append(
                    f"имя: «{html.escape(old_member.display_name)}» → "
                    f"<b>«{html.escape(updated_member.display_name)}»</b>"
                )
            else:
                changes.append(f"имя → <b>«{html.escape(updated_member.display_name)}»</b>")
        if payload.periods is not None:
            summary = html.escape(
                format_periods_summary(
                    [(p.persons_x100, p.start_at, p.end_at) for p in updated_periods],
                    trip.timezone,
                )
            )
            changes.append(f"периоды участия ({summary})")

    if changes:
        await notify_member_change(
            runtime.bot,
            auth_ctx.group.telegram_chat_id,
            text=(
                f"⚙️ <b>Админ {html.escape(auth_ctx.user.display_name)}</b> обновил(а) "
                f"участника <b>{html.escape(updated_member_name)}</b>: {'; '.join(changes)}."
            ),
        )
    return await _build_trip_detail(repo, trip_id, auth_ctx)


# ------------------------------------------------------------------
# Expenses
# ------------------------------------------------------------------


@api_router.post(
    "/groups/{group_id}/trips/{trip_id}/expenses",
    response_model=TripDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_expense_api(
    group_id: int,
    trip_id: int,
    payload: CreateExpenseRequest,
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
) -> TripDetailResponse:
    auth_ctx = await _auth(request, group_id, x_telegram_init_data)
    runtime = request.app.state.runtime
    repo: TripRepository = runtime.repo
    await _require_trip_in_group(repo, group_id, trip_id)

    shares = tuple(
        ExpenseShareInput(
            member_id=s.member_id,
            weight_x100=s.weight_x100,
            amount_kopecks=s.amount_kopecks,
        )
        for s in payload.shares
    )

    try:
        expense, created = await repo.create_expense(
            trip_id=trip_id,
            payer_member_id=payload.payer_member_id,
            created_by_user_id=auth_ctx.user.user_id,
            amount_kopecks=payload.amount_kopecks,
            description=payload.description,
            spent_at=payload.spent_at,
            split_mode=payload.split_mode,
            shares=shares,
            idempotency_key=payload.idempotency_key,
            needs_review=payload.needs_review,
        )
    except (NotFoundError, ConflictError, DomainValidationError) as exc:
        raise _map_repo_error(exc) from exc

    if created:
        snapshot = await repo.get_trip_snapshot(trip_id)
        payer = next((m for m in snapshot.members if m.id == expense.payer_member_id), None)
        by_id = {m.id: m.display_name for m in snapshot.members}
        await notify_expense_created(
            runtime.bot,
            auth_ctx.group.telegram_chat_id,
            actor_name=auth_ctx.user.display_name,
            actor_user_id=auth_ctx.user.user_id,
            payer_name=payer.display_name if payer else f"Member {expense.payer_member_id}",
            payer_user_id=payer.user_id if payer else -1,
            expense=expense,
            timezone_name=snapshot.trip.timezone,
            member_names=by_id,
        )

    return await _build_trip_detail(repo, trip_id, auth_ctx)


@api_router.patch(
    "/groups/{group_id}/trips/{trip_id}/expenses/{expense_id}",
    response_model=TripDetailResponse,
)
async def update_expense_api(
    group_id: int,
    trip_id: int,
    expense_id: int,
    payload: UpdateExpenseRequest,
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
) -> TripDetailResponse:
    auth_ctx = await _auth(request, group_id, x_telegram_init_data)
    runtime = request.app.state.runtime
    repo: TripRepository = runtime.repo
    await _require_trip_in_group(repo, group_id, trip_id)

    old_expense = await repo.get_expense(trip_id, expense_id)
    if old_expense is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Трата не найдена"
        )

    is_owner = old_expense.created_by_user_id == auth_ctx.user.user_id
    if not is_owner and not auth_ctx.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Редактировать можно только свои траты",
        )

    shares = tuple(
        ExpenseShareInput(
            member_id=s.member_id,
            weight_x100=s.weight_x100,
            amount_kopecks=s.amount_kopecks,
        )
        for s in payload.shares
    )

    try:
        updated = await repo.update_expense(
            trip_id=trip_id,
            expense_id=expense_id,
            expected_version=payload.expected_version,
            payer_member_id=payload.payer_member_id,
            amount_kopecks=payload.amount_kopecks,
            description=payload.description,
            spent_at=payload.spent_at,
            split_mode=payload.split_mode,
            shares=shares,
            needs_review=payload.needs_review,
        )
    except (NotFoundError, ConflictError, DomainValidationError) as exc:
        raise _map_repo_error(exc) from exc

    snapshot = await repo.get_trip_snapshot(trip_id)
    by_id = {m.id: m.display_name for m in snapshot.members}
    await notify_expense_updated(
        runtime.bot,
        auth_ctx.group.telegram_chat_id,
        actor_name=auth_ctx.user.display_name,
        actor_user_id=auth_ctx.user.user_id,
        is_foreign_admin_edit=not is_owner,
        old_expense=old_expense,
        new_expense=updated,
        old_payer_name=by_id.get(old_expense.payer_member_id, ""),
        new_payer_name=by_id.get(updated.payer_member_id, ""),
        timezone_name=snapshot.trip.timezone,
        member_names=by_id,
    )

    return await _build_trip_detail(repo, trip_id, auth_ctx)


@api_router.delete(
    "/groups/{group_id}/trips/{trip_id}/expenses/{expense_id}",
    response_model=TripDetailResponse,
)
async def delete_expense_api(
    group_id: int,
    trip_id: int,
    expense_id: int,
    request: Request,
    expected_version: int | None = Query(default=None, ge=1),
    x_telegram_init_data: str | None = Header(default=None),
) -> TripDetailResponse:
    auth_ctx = await _auth(request, group_id, x_telegram_init_data)
    runtime = request.app.state.runtime
    repo: TripRepository = runtime.repo
    await _require_trip_in_group(repo, group_id, trip_id)

    old_expense = await repo.get_expense(trip_id, expense_id)
    if old_expense is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Трата не найдена"
        )

    is_owner = old_expense.created_by_user_id == auth_ctx.user.user_id
    if not is_owner and not auth_ctx.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Удалять можно только свои траты",
        )

    snapshot_before = await repo.get_trip_snapshot(trip_id)
    payer_name = next(
        (m.display_name for m in snapshot_before.members if m.id == old_expense.payer_member_id),
        "",
    )

    try:
        await repo.soft_delete_expense(
            trip_id=trip_id,
            expense_id=expense_id,
            deleted_by_user_id=auth_ctx.user.user_id,
            expected_version=expected_version,
        )
    except (NotFoundError, ConflictError, DomainValidationError) as exc:
        raise _map_repo_error(exc) from exc

    await notify_expense_deleted(
        runtime.bot,
        auth_ctx.group.telegram_chat_id,
        actor_name=auth_ctx.user.display_name,
        actor_user_id=auth_ctx.user.user_id,
        is_foreign_admin_delete=not is_owner,
        expense=old_expense,
        payer_name=payer_name,
        timezone_name=snapshot_before.trip.timezone,
    )

    return await _build_trip_detail(repo, trip_id, auth_ctx)


# ------------------------------------------------------------------
# Exports & Receipt Photo Proxy
# ------------------------------------------------------------------


@api_router.get("/groups/{group_id}/trips/{trip_id}/report.html")
async def download_trip_report_html(
    group_id: int,
    trip_id: int,
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
) -> Response:
    await _auth(request, group_id, x_telegram_init_data)
    repo: TripRepository = request.app.state.runtime.repo
    await _require_trip_in_group(repo, group_id, trip_id)

    snapshot, calc = await repo.calculate_trip_by_id(trip_id)
    html_doc = render_balans_html(snapshot, calc)
    return Response(
        content=html_doc.encode("utf-8"),
        media_type="text/html; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="balans.html"'},
    )


@api_router.get("/groups/{group_id}/trips/{trip_id}/expenses/{expense_id}/receipt")
async def get_expense_receipt_photo(
    group_id: int,
    trip_id: int,
    expense_id: int,
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
) -> Response:
    await _auth(request, group_id, x_telegram_init_data)
    runtime = request.app.state.runtime
    repo: TripRepository = runtime.repo
    await _require_trip_in_group(repo, group_id, trip_id)

    expense = await repo.get_expense(trip_id, expense_id)
    if expense is None or not expense.receipt_photo_file_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Фото чека не найдено"
        )
    if runtime.bot is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Бот недоступен для загрузки фото",
        )

    try:
        tg_file = await runtime.bot.get_file(expense.receipt_photo_file_id)
        if not tg_file.file_path:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Файл чека недоступен"
            )
        buf = io.BytesIO()
        await runtime.bot.download_file(tg_file.file_path, destination=buf)
    except TelegramAPIError as exc:
        logger.warning("Failed to fetch receipt photo %s: %s", expense.receipt_photo_file_id, exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Не удалось загрузить фото чека из Telegram",
        ) from exc

    return Response(
        content=buf.getvalue(),
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=3600"},
    )

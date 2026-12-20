"""Pydantic v2 request and response schemas for the balans_bot REST API."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from backend.calc import SplitMode

MIN_UNIX_TS = 1
MAX_UNIX_TS = 4_102_444_800  # 2100-01-01T00:00:00Z (safe for datetime.fromtimestamp across OSes)
MAX_AMOUNT_KOPECKS = 100_000_000_00
MAX_WEIGHT_X100 = 1_000_000


class GroupDTO(BaseModel):
    id: int
    title: str
    default_timezone: str


class AccessibleGroupDTO(BaseModel):
    id: int
    title: str
    default_timezone: str
    is_admin: bool
    active_trip_id: int | None
    active_trip_name: str | None
    trips_count: int


class MyGroupsResponse(BaseModel):
    user_id: int
    display_name: str
    groups: list[AccessibleGroupDTO]


class ViewerDTO(BaseModel):
    user_id: int
    display_name: str
    is_admin: bool


class TripSummaryDTO(BaseModel):
    id: int
    name: str
    status: Literal["active", "closed"]
    timezone: str
    start_at: int
    end_at: int | None
    inactivity_reminder_days: int = 5


class BootstrapResponse(BaseModel):
    group: GroupDTO
    viewer: ViewerDTO
    active_trip_id: int | None
    initial_expense_id: int | None
    trips: list[TripSummaryDTO]


class PeriodDTO(BaseModel):
    id: int
    persons_x100: int
    start_at: int
    end_at: int | None


class MemberDTO(BaseModel):
    id: int
    user_id: int
    display_name: str
    is_active: bool
    current_persons_x100: int | None
    periods_version: int = 1
    periods: list[PeriodDTO]
    paid_kopecks: int
    share_kopecks: int
    balance_kopecks: int


class ExpenseShareDTO(BaseModel):
    member_id: int
    weight_x100: int | None = None
    amount_kopecks: int | None = None


class ExpenseDTO(BaseModel):
    id: int
    trip_id: int
    payer_member_id: int
    payer_name: str
    created_by_user_id: int
    creator_name: str
    amount_kopecks: int
    description: str
    spent_at: int
    split_mode: SplitMode
    version: int
    shares: list[ExpenseShareDTO]
    allocations: dict[int, int]
    weights_x100: dict[int, int]
    has_receipt_photo: bool
    can_edit: bool
    needs_review: bool = False


class TransferDTO(BaseModel):
    from_member_id: int
    from_name: str
    to_member_id: int
    to_name: str
    amount_kopecks: int


class TripDetailResponse(BaseModel):
    trip: TripSummaryDTO
    viewer_member_id: int | None
    viewer_is_active: bool
    total_kopecks: int
    members: list[MemberDTO]
    expenses: list[ExpenseDTO]
    transfers: list[TransferDTO]


# ------------------------------------------------------------------
# Request payloads
# ------------------------------------------------------------------


class CreateTripRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    timezone: str | None = None
    copy_from_trip_id: int | None = None


class UpdateTripRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    timezone: str | None = None
    inactivity_reminder_days: int | None = Field(default=None, ge=0, le=365)


class JoinTripRequest(BaseModel):
    persons_x100: int = Field(gt=0, le=10_000)
    start_mode: Literal["trip_start", "now"] = "trip_start"
    display_name: str | None = Field(default=None, max_length=80)


class PeriodInputDTO(BaseModel):
    persons_x100: int = Field(gt=0, le=10_000)
    start_at: int = Field(ge=MIN_UNIX_TS, le=MAX_UNIX_TS)
    end_at: int | None = Field(default=None, ge=MIN_UNIX_TS, le=MAX_UNIX_TS)


class UpdateMemberRequest(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    periods: list[PeriodInputDTO] | None = None
    expected_periods_version: int | None = Field(default=None, ge=1)


class ExpenseShareInputDTO(BaseModel):
    member_id: int
    weight_x100: int | None = Field(default=None, ge=0, le=MAX_WEIGHT_X100)
    amount_kopecks: int | None = Field(
        default=None, ge=-MAX_AMOUNT_KOPECKS, le=MAX_AMOUNT_KOPECKS
    )


class CreateExpenseRequest(BaseModel):
    payer_member_id: int
    amount_kopecks: int = Field(ge=-MAX_AMOUNT_KOPECKS, le=MAX_AMOUNT_KOPECKS)
    description: str = Field(min_length=1, max_length=300)
    spent_at: int | None = Field(default=None, ge=MIN_UNIX_TS, le=MAX_UNIX_TS)
    split_mode: SplitMode = SplitMode.BY_FAMILY_AUTO
    shares: list[ExpenseShareInputDTO] = Field(default_factory=list)
    idempotency_key: str = Field(min_length=8, max_length=128)
    needs_review: bool = False

    @field_validator("amount_kopecks")
    @classmethod
    def _validate_non_zero_amount(cls, value: int) -> int:
        if value == 0:
            raise ValueError("Сумма не может быть равна нулю")
        return value


class UpdateExpenseRequest(BaseModel):
    expected_version: int = Field(ge=1)
    payer_member_id: int
    amount_kopecks: int = Field(ge=-MAX_AMOUNT_KOPECKS, le=MAX_AMOUNT_KOPECKS)
    description: str = Field(min_length=1, max_length=300)
    spent_at: int = Field(ge=MIN_UNIX_TS, le=MAX_UNIX_TS)
    split_mode: SplitMode
    shares: list[ExpenseShareInputDTO] = Field(default_factory=list)
    needs_review: bool | None = None

    @field_validator("amount_kopecks")
    @classmethod
    def _validate_non_zero_amount(cls, value: int) -> int:
        if value == 0:
            raise ValueError("Сумма не может быть равна нулю")
        return value

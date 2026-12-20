"""Pure integer financial calculation engine for balans_bot v2.

Invariants:
- Zero floating-point arithmetic anywhere in this module.
- Money is stored in integer kopecks (`amount_kopecks`).
- Family sizes and weights are stored in integer hundredths (`persons_x100`, `weight_x100`).
- Participation intervals are half-open `[start_at, end_at)` (`end_at is None` means open-ended).
- Remainders are distributed deterministically via the Largest Remainder Method
  with tie-breaker `(remainder DESC, (member_id + expense_id) % N, member_id ASC)`.
- Sum of member balances across a trip is always strictly 0.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from itertools import pairwise
from zoneinfo import ZoneInfo


class SplitMode(StrEnum):
    BY_FAMILY_AUTO = "by_family_auto"
    SELECTED = "selected"
    CUSTOM_WEIGHTS = "custom_weights"
    EXACT_AMOUNTS = "exact_amounts"


class CalculationError(ValueError):
    """Base error for invalid financial inputs or invariant violations."""


class NoActiveParticipantsError(CalculationError):
    """Raised when a by_family_auto expense has 0 active participants at spent_at."""


class OverlappingPeriodsError(CalculationError):
    """Raised when a member has overlapping [start_at, end_at) participation intervals."""


@dataclass(frozen=True, slots=True)
class MemberInfo:
    member_id: int
    user_id: int
    display_name: str


@dataclass(frozen=True, slots=True)
class MemberPeriod:
    member_id: int
    persons_x100: int
    start_at: int
    end_at: int | None


@dataclass(frozen=True, slots=True)
class ExpenseShareInput:
    member_id: int
    weight_x100: int | None = None
    amount_kopecks: int | None = None


@dataclass(frozen=True, slots=True)
class ExpenseInput:
    expense_id: int
    payer_member_id: int
    amount_kopecks: int
    spent_at: int
    split_mode: SplitMode
    shares: tuple[ExpenseShareInput, ...] = ()
    description: str = ""


@dataclass(frozen=True, slots=True)
class ExpenseAllocation:
    expense_id: int
    allocations: dict[int, int]  # member_id -> kopecks
    weights_x100: dict[int, int]  # member_id -> effective weight_x100 (empty for exact_amounts)


@dataclass(frozen=True, slots=True)
class MemberBalance:
    member_id: int
    user_id: int
    display_name: str
    paid_kopecks: int
    share_kopecks: int
    balance_kopecks: int  # paid - share (> 0: owed money, < 0: owes money)


@dataclass(frozen=True, slots=True)
class Transfer:
    from_member_id: int
    to_member_id: int
    amount_kopecks: int


@dataclass(frozen=True, slots=True)
class TripCalculation:
    total_kopecks: int
    balances: dict[int, MemberBalance]
    expense_allocations: list[ExpenseAllocation]
    transfers: list[Transfer]


def validate_member_periods(periods: list[MemberPeriod]) -> None:
    """Validate that each period is well-formed and no two periods for the same member overlap.

    Half-open intervals [a, b) and [b, c) are adjacent and valid.
    """
    by_member: dict[int, list[MemberPeriod]] = defaultdict(list)
    for p in periods:
        if p.persons_x100 <= 0:
            raise CalculationError(
                f"persons_x100 must be positive (got {p.persons_x100} for member {p.member_id})"
            )
        if p.end_at is not None and p.end_at <= p.start_at:
            raise CalculationError(
                f"Invalid period [{p.start_at}, {p.end_at}) for member {p.member_id}"
            )
        by_member[p.member_id].append(p)

    for member_id, member_periods in by_member.items():
        sorted_p = sorted(member_periods, key=lambda x: (x.start_at, x.end_at or 10**18))
        for prev, curr in pairwise(sorted_p):
            if prev.end_at is None or curr.start_at < prev.end_at:
                raise OverlappingPeriodsError(
                    f"Overlapping periods for member {member_id}: "
                    f"[{prev.start_at}, {prev.end_at}) and [{curr.start_at}, {curr.end_at})"
                )


def active_weights_at(
    periods: list[MemberPeriod],
    spent_at: int,
) -> dict[int, int]:
    """Return {member_id: persons_x100} for all members active at spent_at.

    Uses half-open interval check: start_at <= spent_at < end_at (or end_at is None).
    """
    result: dict[int, int] = {}
    for p in periods:
        if p.start_at <= spent_at and (p.end_at is None or spent_at < p.end_at):
            if p.member_id in result:
                raise OverlappingPeriodsError(
                    f"Member {p.member_id} has overlapping periods at timestamp {spent_at}"
                )
            result[p.member_id] = p.persons_x100
    return result


def find_orphaned_auto_expenses(
    periods: list[MemberPeriod],
    expenses: list[ExpenseInput],
) -> list[int]:
    """Return IDs of by_family_auto expenses that would have 0 active participants."""
    orphaned: list[int] = []
    for exp in expenses:
        if exp.split_mode == SplitMode.BY_FAMILY_AUTO:
            weights = active_weights_at(periods, exp.spent_at)
            if not weights:
                orphaned.append(exp.expense_id)
    return orphaned


def allocate_by_weights(
    *,
    expense_id: int,
    amount_kopecks: int,
    weights: dict[int, int],
) -> dict[int, int]:
    """Split non-zero amount_kopecks proportionally to positive integer weights using Largest Remainder.

    Supports negative amounts (refunds) symmetrically by allocating abs(amount_kopecks) and negating.
    Tie-breaker: (remainder DESC, (member_id + expense_id) % N ASC, member_id ASC).
    """
    if amount_kopecks == 0:
        raise CalculationError("amount_kopecks must be non-zero, got 0")

    sign = -1 if amount_kopecks < 0 else 1
    abs_amount = abs(amount_kopecks)

    positive: list[tuple[int, int]] = []
    zero_members: list[int] = []
    for member_id, weight in weights.items():
        if weight < 0:
            raise CalculationError(f"Negative weight {weight} for member {member_id}")
        if weight > 0:
            positive.append((member_id, weight))
        else:
            zero_members.append(member_id)

    if not positive:
        raise CalculationError("Total weight must be greater than zero")

    total_weight = sum(w for _, w in positive)
    n = len(positive)

    bases: dict[int, int] = {mid: 0 for mid in zero_members}
    remainders: list[tuple[int, int]] = []  # (member_id, remainder)
    base_sum = 0

    for member_id, weight in positive:
        numerator = abs_amount * weight
        base = numerator // total_weight
        rem = numerator % total_weight
        bases[member_id] = base
        base_sum += base
        remainders.append((member_id, rem))

    leftover = abs_amount - base_sum
    assert 0 <= leftover < n

    if leftover > 0:
        remainders.sort(
            key=lambda item: (
                -item[1],  # remainder DESC
                (item[0] + expense_id) % n,  # deterministic fair rotation
                item[0],  # final deterministic tie-breaker
            )
        )
        for member_id, _ in remainders[:leftover]:
            bases[member_id] += 1

    if sign < 0:
        bases = {mid: (-val if val else 0) for mid, val in bases.items()}

    assert sum(bases.values()) == amount_kopecks
    return bases


def allocate_expense(
    expense: ExpenseInput,
    periods: list[MemberPeriod],
    known_member_ids: set[int] | None = None,
) -> ExpenseAllocation:
    """Compute per-member kopeck allocation for a single expense."""
    if expense.amount_kopecks == 0:
        raise CalculationError(
            f"Expense {expense.expense_id} amount must be non-zero, got 0"
        )

    if known_member_ids is not None and expense.payer_member_id not in known_member_ids:
        raise CalculationError(
            f"Expense {expense.expense_id} payer_member_id={expense.payer_member_id} not in trip"
        )

    mode = expense.split_mode

    if mode == SplitMode.BY_FAMILY_AUTO:
        weights = active_weights_at(periods, expense.spent_at)
        if not weights:
            raise NoActiveParticipantsError(
                f"Expense {expense.expense_id} has no active participants at {expense.spent_at}"
            )
        allocations = allocate_by_weights(
            expense_id=expense.expense_id,
            amount_kopecks=expense.amount_kopecks,
            weights=weights,
        )
        return ExpenseAllocation(
            expense_id=expense.expense_id,
            allocations=allocations,
            weights_x100=weights,
        )

    if mode in (SplitMode.SELECTED, SplitMode.CUSTOM_WEIGHTS):
        if not expense.shares:
            raise CalculationError(
                f"Expense {expense.expense_id} ({mode.value}) requires explicit shares"
            )
        weights_map: dict[int, int] = {}
        for share in expense.shares:
            if known_member_ids is not None and share.member_id not in known_member_ids:
                raise CalculationError(
                    f"Share member_id={share.member_id} not in trip for expense {expense.expense_id}"
                )
            if share.member_id in weights_map:
                raise CalculationError(
                    f"Duplicate share for member_id={share.member_id} in expense {expense.expense_id}"
                )
            if share.weight_x100 is None:
                raise CalculationError(
                    f"Missing weight_x100 for member_id={share.member_id} in expense {expense.expense_id}"
                )
            if share.weight_x100 < 0:
                raise CalculationError(
                    f"Negative weight_x100 for member_id={share.member_id} in expense {expense.expense_id}"
                )
            weights_map[share.member_id] = share.weight_x100

        if sum(weights_map.values()) <= 0:
            raise CalculationError(
                f"Sum of weights must be > 0 for expense {expense.expense_id}"
            )

        allocations = allocate_by_weights(
            expense_id=expense.expense_id,
            amount_kopecks=expense.amount_kopecks,
            weights=weights_map,
        )
        return ExpenseAllocation(
            expense_id=expense.expense_id,
            allocations=allocations,
            weights_x100=weights_map,
        )

    if mode == SplitMode.EXACT_AMOUNTS:
        if not expense.shares:
            raise CalculationError(
                f"Expense {expense.expense_id} (exact_amounts) requires explicit shares"
            )
        allocations_exact: dict[int, int] = {}
        for share in expense.shares:
            if known_member_ids is not None and share.member_id not in known_member_ids:
                raise CalculationError(
                    f"Share member_id={share.member_id} not in trip for expense {expense.expense_id}"
                )
            if share.member_id in allocations_exact:
                raise CalculationError(
                    f"Duplicate share for member_id={share.member_id} in expense {expense.expense_id}"
                )
            if share.amount_kopecks is None:
                raise CalculationError(
                    f"Missing amount_kopecks for member_id={share.member_id} in expense {expense.expense_id}"
                )
            if expense.amount_kopecks > 0 and share.amount_kopecks < 0:
                raise CalculationError(
                    f"Negative amount_kopecks for member_id={share.member_id} in expense {expense.expense_id}"
                )
            if expense.amount_kopecks < 0 and share.amount_kopecks > 0:
                raise CalculationError(
                    f"Positive amount_kopecks for member_id={share.member_id} in refund {expense.expense_id}"
                )
            allocations_exact[share.member_id] = share.amount_kopecks

        shares_sum = sum(allocations_exact.values())
        if shares_sum != expense.amount_kopecks:
            raise CalculationError(
                f"Exact amounts sum ({shares_sum}) does not equal expense amount "
                f"({expense.amount_kopecks}) for expense {expense.expense_id}"
            )

        return ExpenseAllocation(
            expense_id=expense.expense_id,
            allocations=allocations_exact,
            weights_x100={},
        )

    raise CalculationError(f"Unsupported split_mode: {mode!r}")


def minimize_transfers(balances_kopecks: dict[int, int]) -> list[Transfer]:
    """Compute a minimal-like settlement plan: exact pair matching + greedy max-debtor/max-creditor.

    Positive balance = creditor (should receive money).
    Negative balance = debtor (should pay money).
    """
    if sum(balances_kopecks.values()) != 0:
        raise CalculationError(
            f"Balances must sum to 0 before settling, got {sum(balances_kopecks.values())}"
        )

    debtors: dict[int, int] = {
        mid: -bal for mid, bal in balances_kopecks.items() if bal < 0
    }
    creditors: dict[int, int] = {
        mid: bal for mid, bal in balances_kopecks.items() if bal > 0
    }

    transfers: list[Transfer] = []

    # Pass 1: collapse exact pairs (debt == credit).
    for debtor_id in sorted(debtors.keys(), key=lambda mid: (-debtors[mid], mid)):
        debt = debtors.get(debtor_id)
        if debt is None:
            continue
        matching_creditors = [
            cid for cid, credit in creditors.items() if credit == debt
        ]
        if matching_creditors:
            creditor_id = min(matching_creditors)
            transfers.append(
                Transfer(
                    from_member_id=debtor_id,
                    to_member_id=creditor_id,
                    amount_kopecks=debt,
                )
            )
            del debtors[debtor_id]
            del creditors[creditor_id]

    # Pass 2: greedily match largest remaining debtor with largest remaining creditor.
    while debtors and creditors:
        debtor_id = min(debtors.keys(), key=lambda mid: (-debtors[mid], mid))
        creditor_id = min(creditors.keys(), key=lambda mid: (-creditors[mid], mid))

        debt = debtors[debtor_id]
        credit = creditors[creditor_id]
        amount = min(debt, credit)

        transfers.append(
            Transfer(
                from_member_id=debtor_id,
                to_member_id=creditor_id,
                amount_kopecks=amount,
            )
        )

        if debt == amount:
            del debtors[debtor_id]
        else:
            debtors[debtor_id] = debt - amount

        if credit == amount:
            del creditors[creditor_id]
        else:
            creditors[creditor_id] = credit - amount

    assert not debtors and not creditors
    transfers.sort(key=lambda t: (-t.amount_kopecks, t.from_member_id, t.to_member_id))
    return transfers


def calculate_trip(
    *,
    members: list[MemberInfo],
    periods: list[MemberPeriod],
    expenses: list[ExpenseInput],
) -> TripCalculation:
    """Calculate full trip balances, per-expense allocations, and transfer plan."""
    validate_member_periods(periods)

    member_map: dict[int, MemberInfo] = {}
    for m in members:
        if m.member_id in member_map:
            raise CalculationError(f"Duplicate member_id={m.member_id}")
        member_map[m.member_id] = m

    known_ids = set(member_map.keys())
    for p in periods:
        if p.member_id not in known_ids:
            raise CalculationError(f"Period references unknown member_id={p.member_id}")

    paid_map: dict[int, int] = {mid: 0 for mid in known_ids}
    share_map: dict[int, int] = {mid: 0 for mid in known_ids}
    expense_allocations: list[ExpenseAllocation] = []
    total_kopecks = 0

    for exp in expenses:
        alloc = allocate_expense(exp, periods, known_member_ids=known_ids)
        expense_allocations.append(alloc)
        total_kopecks += exp.amount_kopecks
        paid_map[exp.payer_member_id] += exp.amount_kopecks
        for mid, share_kop in alloc.allocations.items():
            share_map[mid] += share_kop

    balances: dict[int, MemberBalance] = {}
    raw_balances: dict[int, int] = {}
    for m in members:
        paid = paid_map[m.member_id]
        share = share_map[m.member_id]
        bal = paid - share
        balances[m.member_id] = MemberBalance(
            member_id=m.member_id,
            user_id=m.user_id,
            display_name=m.display_name,
            paid_kopecks=paid,
            share_kopecks=share,
            balance_kopecks=bal,
        )
        raw_balances[m.member_id] = bal

    assert sum(raw_balances.values()) == 0
    transfers = minimize_transfers(raw_balances)

    return TripCalculation(
        total_kopecks=total_kopecks,
        balances=balances,
        expense_allocations=expense_allocations,
        transfers=transfers,
    )


def format_rubles(
    kopecks: int,
    *,
    signed: bool = False,
    with_currency: bool = True,
    nbsp: bool = False,
) -> str:
    """Format integer kopecks as rubles; hide ',00' when exact whole rubles.

    Examples:
      1589000 -> '15 890 ₽'
      1589033 -> '15 890,33 ₽'
      -50000  -> '-500 ₽'
      50000 (signed=True) -> '+500 ₽'
    """
    if kopecks < 0:
        sign = "-"
        abs_kop = -kopecks
    elif kopecks > 0 and signed:
        sign = "+"
        abs_kop = kopecks
    else:
        sign = ""
        abs_kop = kopecks

    sep = "\u00a0" if nbsp else " "
    rub = abs_kop // 100
    kop = abs_kop % 100
    rub_str = f"{rub:,}".replace(",", sep)

    if kop == 0:
        num_str = f"{sign}{rub_str}"
    else:
        num_str = f"{sign}{rub_str},{kop:02d}"

    return f"{num_str}{sep}₽" if with_currency else num_str


def format_persons(persons_x100: int) -> str:
    """Format persons_x100 cleanly: 200 -> '2', 250 -> '2,5', 125 -> '1,25'."""
    whole = persons_x100 // 100
    frac = persons_x100 % 100
    if frac == 0:
        return str(whole)
    if frac % 10 == 0:
        return f"{whole},{frac // 10}"
    return f"{whole},{frac:02d}"


def format_timestamp(ts: int, timezone_name: str, fmt: str = "%d.%m.%Y %H:%M") -> str:
    """Format a UTC unix timestamp in the trip's IANA timezone."""
    tz = ZoneInfo(timezone_name)
    return datetime.fromtimestamp(ts, tz=tz).strftime(fmt)

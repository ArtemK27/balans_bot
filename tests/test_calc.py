"""Exhaustive unit tests for pure integer financial math in backend/calc.py."""

from __future__ import annotations

import pytest

from backend.calc import (
    CalculationError,
    ExpenseInput,
    ExpenseShareInput,
    MemberInfo,
    MemberPeriod,
    NoActiveParticipantsError,
    OverlappingPeriodsError,
    SplitMode,
    active_weights_at,
    allocate_by_weights,
    calculate_trip,
    find_orphaned_auto_expenses,
    format_persons,
    format_rubles,
    format_timestamp,
    minimize_transfers,
    validate_member_periods,
)


def _apply_transfers(balances: dict[int, int], transfers) -> dict[int, int]:
    result = dict(balances)
    for t in transfers:
        assert t.amount_kopecks > 0
        result[t.from_member_id] += t.amount_kopecks
        result[t.to_member_id] -= t.amount_kopecks
    return result


class TestPeriodsAndHalfOpenIntervals:
    def test_half_open_boundaries(self) -> None:
        periods = [
            MemberPeriod(member_id=1, persons_x100=200, start_at=100, end_at=200),
            MemberPeriod(member_id=1, persons_x100=300, start_at=200, end_at=None),
            MemberPeriod(member_id=2, persons_x100=250, start_at=150, end_at=300),
        ]
        validate_member_periods(periods)

        assert active_weights_at(periods, 99) == {}
        assert active_weights_at(periods, 100) == {1: 200}
        assert active_weights_at(periods, 149) == {1: 200}
        assert active_weights_at(periods, 150) == {1: 200, 2: 250}
        assert active_weights_at(periods, 199) == {1: 200, 2: 250}
        # Exact boundary 200: [100, 200) ended, [200, None) started.
        assert active_weights_at(periods, 200) == {1: 300, 2: 250}
        # Exact boundary 300: member 2 ended at 300.
        assert active_weights_at(periods, 300) == {1: 300}

    def test_overlapping_periods_rejected(self) -> None:
        with pytest.raises(OverlappingPeriodsError):
            validate_member_periods(
                [
                    MemberPeriod(member_id=1, persons_x100=200, start_at=100, end_at=250),
                    MemberPeriod(member_id=1, persons_x100=100, start_at=200, end_at=300),
                ]
            )

        with pytest.raises(OverlappingPeriodsError):
            validate_member_periods(
                [
                    MemberPeriod(member_id=1, persons_x100=200, start_at=100, end_at=None),
                    MemberPeriod(member_id=1, persons_x100=100, start_at=200, end_at=300),
                ]
            )

    def test_invalid_period_bounds_or_persons_rejected(self) -> None:
        with pytest.raises(CalculationError):
            validate_member_periods(
                [MemberPeriod(member_id=1, persons_x100=200, start_at=200, end_at=200)]
            )
        with pytest.raises(CalculationError):
            validate_member_periods(
                [MemberPeriod(member_id=1, persons_x100=0, start_at=100, end_at=None)]
            )

    def test_find_orphaned_auto_expenses(self) -> None:
        periods = [
            MemberPeriod(member_id=1, persons_x100=200, start_at=100, end_at=200),
        ]
        expenses = [
            ExpenseInput(1, 1, 1000, 150, SplitMode.BY_FAMILY_AUTO),
            ExpenseInput(2, 1, 1000, 200, SplitMode.BY_FAMILY_AUTO),  # exact end_at -> orphaned!
            ExpenseInput(
                3,
                1,
                1000,
                250,
                SplitMode.EXACT_AMOUNTS,
                shares=(ExpenseShareInput(1, amount_kopecks=1000),),
            ),  # manual mode is NOT orphaned
        ]
        assert find_orphaned_auto_expenses(periods, expenses) == [2]


class TestLargestRemainderAllocation:
    def test_equal_weights_rotates_extra_kopeck_fairly(self) -> None:
        weights = {1: 100, 2: 100, 3: 100}
        extra_recipients: list[int] = []
        for exp_id in (1, 2, 3):
            alloc = allocate_by_weights(
                expense_id=exp_id,
                amount_kopecks=100,
                weights=weights,
            )
            assert sum(alloc.values()) == 100
            assert sorted(alloc.values()) == [33, 33, 34]
            extra_recipients.append(next(m for m, v in alloc.items() if v == 34))
        # Across 3 consecutive expense IDs, each of the 3 members gets the extra kopeck once.
        assert set(extra_recipients) == {1, 2, 3}

    def test_fractional_persons_exact_integer_sum(self) -> None:
        # 2.5 vs 1.5 vs 1.0 -> weights 250, 150, 100 (total 500)
        weights = {10: 250, 20: 150, 30: 100}
        for amount in (1, 2, 3, 7, 99, 100, 333, 566450, 999999):
            alloc = allocate_by_weights(
                expense_id=42,
                amount_kopecks=amount,
                weights=weights,
            )
            assert sum(alloc.values()) == amount
            assert all(isinstance(v, int) and v >= 0 for v in alloc.values())

    def test_zero_weight_member_gets_zero(self) -> None:
        alloc = allocate_by_weights(
            expense_id=5,
            amount_kopecks=1000,
            weights={1: 200, 2: 0, 3: 300},
        )
        assert alloc == {1: 400, 2: 0, 3: 600}

    def test_largest_remainder_prefers_higher_remainder(self) -> None:
        # Total weight 7, amount 10:
        # m1 (w=3): 30/7 = 4 rem 2
        # m2 (w=2): 20/7 = 2 rem 6
        # m3 (w=2): 20/7 = 2 rem 6
        # base sum = 8, leftover = 2 -> m2 and m3 get +1 (remainders 6 > 2).
        alloc = allocate_by_weights(
            expense_id=1,
            amount_kopecks=10,
            weights={1: 3, 2: 2, 3: 2},
        )
        assert alloc == {1: 4, 2: 3, 3: 3}


class TestAllFourSplitModesAndEdgeCases:
    def test_all_four_modes_in_one_trip(self) -> None:
        members = [
            MemberInfo(1, 101, "Ивановы"),
            MemberInfo(2, 102, "Петровы"),
            MemberInfo(3, 103, "Сидоровы"),
        ]
        periods = [
            MemberPeriod(1, 200, 1000, None),  # 2
            MemberPeriod(2, 250, 1000, None),  # 2.5
            MemberPeriod(3, 150, 1000, None),  # 1.5
        ]
        expenses = [
            # 1. by_family_auto: 6000 RUB across 2 + 2.5 + 1.5 = 6 -> 2000, 2500, 1500
            ExpenseInput(1, 1, 6000_00, 1100, SplitMode.BY_FAMILY_AUTO, description="Продукты"),
            # 2. selected (1:1 equal on alcohol between m1 and m2): 3000 RUB -> 1500 each
            ExpenseInput(
                2,
                2,
                3000_00,
                1200,
                SplitMode.SELECTED,
                shares=(
                    ExpenseShareInput(1, weight_x100=100),
                    ExpenseShareInput(2, weight_x100=100),
                ),
                description="Алкоголь",
            ),
            # 3. custom_weights (days 11 / 10 / 12 = 33): 3300 RUB -> 1100, 1000, 1200
            ExpenseInput(
                3,
                3,
                3300_00,
                1300,
                SplitMode.CUSTOM_WEIGHTS,
                shares=(
                    ExpenseShareInput(1, weight_x100=1100),
                    ExpenseShareInput(2, weight_x100=1000),
                    ExpenseShareInput(3, weight_x100=1200),
                ),
                description="Коттедж",
            ),
            # 4. exact_amounts: 1000 RUB -> m1: 700, m3: 300
            ExpenseInput(
                4,
                2,
                1000_00,
                1400,
                SplitMode.EXACT_AMOUNTS,
                shares=(
                    ExpenseShareInput(1, amount_kopecks=700_00),
                    ExpenseShareInput(3, amount_kopecks=300_00),
                ),
                description="Аптека",
            ),
        ]

        calc = calculate_trip(members=members, periods=periods, expenses=expenses)
        assert calc.total_kopecks == 13300_00

        # m1 paid 6000, share = 2000 + 1500 + 1100 + 700 = 5300 -> bal +700
        assert calc.balances[1].paid_kopecks == 6000_00
        assert calc.balances[1].share_kopecks == 5300_00
        assert calc.balances[1].balance_kopecks == 700_00

        # m2 paid 4000, share = 2500 + 1500 + 1000 + 0 = 5000 -> bal -1000
        assert calc.balances[2].paid_kopecks == 4000_00
        assert calc.balances[2].share_kopecks == 5000_00
        assert calc.balances[2].balance_kopecks == -1000_00

        # m3 paid 3300, share = 1500 + 0 + 1200 + 300 = 3000 -> bal +300
        assert calc.balances[3].paid_kopecks == 3300_00
        assert calc.balances[3].share_kopecks == 3000_00
        assert calc.balances[3].balance_kopecks == 300_00

        raw = {mid: b.balance_kopecks for mid, b in calc.balances.items()}
        assert sum(raw.values()) == 0
        settled = _apply_transfers(raw, calc.transfers)
        assert all(v == 0 for v in settled.values())

    def test_inactive_payer_and_late_joiner_and_family_size_change(self) -> None:
        members = [
            MemberInfo(1, 101, "Алексей"),
            MemberInfo(2, 102, "Борис"),
            MemberInfo(3, 103, "Виктор"),
        ]
        # Алексей: active [0, 100) with 2, then [100, None) with 3
        # Борис: joined late at t=100 with 2
        # Виктор: active only [0, 50) with 1, then left at 50 — but PAID an expense at t=150!
        periods = [
            MemberPeriod(1, 200, 0, 100),
            MemberPeriod(1, 300, 100, None),
            MemberPeriod(2, 200, 100, None),
            MemberPeriod(3, 100, 0, 50),
        ]
        expenses = [
            # t=20: active m1 (2), m3 (1) -> 300 RUB -> m1: 200, m3: 100
            ExpenseInput(1, 1, 300_00, 20, SplitMode.BY_FAMILY_AUTO),
            # t=150: paid by INACTIVE m3! Active: m1 (3), m2 (2) -> 500 RUB -> m1: 300, m2: 200
            ExpenseInput(2, 3, 500_00, 150, SplitMode.BY_FAMILY_AUTO),
        ]

        calc = calculate_trip(members=members, periods=periods, expenses=expenses)
        assert calc.balances[1].paid_kopecks == 300_00
        assert calc.balances[1].share_kopecks == 500_00
        assert calc.balances[1].balance_kopecks == -200_00

        assert calc.balances[2].paid_kopecks == 0
        assert calc.balances[2].share_kopecks == 200_00
        assert calc.balances[2].balance_kopecks == -200_00

        assert calc.balances[3].paid_kopecks == 500_00
        assert calc.balances[3].share_kopecks == 100_00
        assert calc.balances[3].balance_kopecks == 400_00

        assert len(calc.transfers) == 2
        raw = {mid: b.balance_kopecks for mid, b in calc.balances.items()}
        assert all(v == 0 for v in _apply_transfers(raw, calc.transfers).values())

    def test_retrospective_period_edit_recalculates_auto_expense(self) -> None:
        members = [MemberInfo(1, 101, "A"), MemberInfo(2, 102, "B")]
        exp = [ExpenseInput(1, 1, 1000_00, 500, SplitMode.BY_FAMILY_AUTO)]

        # Before edit: B joined from t=600 (after expense) -> A pays all 1000
        calc_before = calculate_trip(
            members=members,
            periods=[
                MemberPeriod(1, 200, 0, None),
                MemberPeriod(2, 200, 600, None),
            ],
            expenses=exp,
        )
        assert calc_before.balances[1].balance_kopecks == 0
        assert calc_before.balances[2].balance_kopecks == 0

        # After retrospective edit: B started from t=0 -> 500/500
        calc_after = calculate_trip(
            members=members,
            periods=[
                MemberPeriod(1, 200, 0, None),
                MemberPeriod(2, 200, 0, None),
            ],
            expenses=exp,
        )
        assert calc_after.balances[1].balance_kopecks == 500_00
        assert calc_after.balances[2].balance_kopecks == -500_00

    def test_auto_expense_with_zero_active_participants_raises(self) -> None:
        members = [MemberInfo(1, 101, "A")]
        periods = [MemberPeriod(1, 200, 100, 200)]
        expenses = [ExpenseInput(1, 1, 500_00, 250, SplitMode.BY_FAMILY_AUTO)]
        with pytest.raises(NoActiveParticipantsError):
            calculate_trip(members=members, periods=periods, expenses=expenses)

    def test_exact_amounts_mismatch_raises(self) -> None:
        members = [MemberInfo(1, 101, "A"), MemberInfo(2, 102, "B")]
        expenses = [
            ExpenseInput(
                1,
                1,
                1000_00,
                100,
                SplitMode.EXACT_AMOUNTS,
                shares=(
                    ExpenseShareInput(1, amount_kopecks=400_00),
                    ExpenseShareInput(2, amount_kopecks=500_00),
                ),
            )
        ]
        with pytest.raises(CalculationError):
            calculate_trip(members=members, periods=[], expenses=expenses)


class TestMinimizeTransfers:
    def test_exact_pair_collapsing_beats_naive_greedy(self) -> None:
        # Exact pair (m1: -100, m2: +100) and (m3: -60, m4: +60), plus (m5: -40, m6: +40)
        # If greedy matched m1(-100) with m2(+100), etc., exact pairs give exactly 3 transfers.
        # Better example where greedy without exact-pair pass produces 4 instead of 3:
        # Debtors: A=-90, B=-50, C=-40 (sum -180)
        # Creditors: X=+80, Y=+50, Z=+50 (sum +180)
        # Exact pair B(-50) <-> Y(+50) leaves A(-90), C(-40) vs X(+80), Z(+50) ->
        # A->X (80), A->Z (10), C->Z (40) => 4 transfers.
        # Even better: Debtors A=-100, B=-70; Creditors X=+100, Y=+70 -> 2 transfers.
        # And Debtors A=-100, B=-50, C=-50; Creditors X=+110, Y=+50, Z=+40 ->
        # Exact pair B(-50)->Y(+50) leaves A(-100), C(-50) vs X(+110), Z(+40) ->
        # A->X(100), C->X(10), C->Z(40) = 4 transfers, whereas without exact pair:
        # A(-100)->X(+110), B(-50)->Y(+50)...
        # Classic exact-pair case: Debtors A=-60, B=-50, C=-40; Creditors X=+90, Y=+60.
        # Without exact pair: A(-60)->X(+90), B(-50)->Y(+60), C(-40)->X(+30)+Y(+10) = 4 transfers!
        # WITH exact pair A(-60)->Y(+60): remaining B(-50)->X(+90), C(-40)->X(+40) = ONLY 3 transfers!
        balances = {1: -60, 2: -50, 3: -40, 4: 90, 5: 60}
        transfers = minimize_transfers(balances)
        assert len(transfers) == 3
        settled = _apply_transfers(balances, transfers)
        assert all(v == 0 for v in settled.values())

    def test_already_zero_balances(self) -> None:
        assert minimize_transfers({1: 0, 2: 0, 3: 0}) == []

    def test_nonzero_balance_sum_rejected(self) -> None:
        with pytest.raises(CalculationError):
            minimize_transfers({1: 100, 2: -99})


class TestFormattingAndTimezones:
    def test_format_rubles(self) -> None:
        assert format_rubles(1589000) == "15 890 ₽"
        assert format_rubles(1589033) == "15 890,33 ₽"
        assert format_rubles(0) == "0 ₽"
        assert format_rubles(-50000) == "-500 ₽"
        assert format_rubles(-50005) == "-500,05 ₽"
        assert format_rubles(50000, signed=True) == "+500 ₽"
        assert format_rubles(123456, with_currency=False) == "1 234,56"

    def test_format_persons(self) -> None:
        assert format_persons(200) == "2"
        assert format_persons(250) == "2,5"
        assert format_persons(50) == "0,5"
        assert format_persons(125) == "1,25"

    def test_format_timestamp_respects_trip_timezone(self) -> None:
        # 2026-07-15 12:00:00 UTC = 1784116800
        ts = 1784116800
        assert format_timestamp(ts, "UTC") == "15.07.2026 12:00"
        assert format_timestamp(ts, "Europe/Moscow") == "15.07.2026 15:00"
        assert format_timestamp(ts, "Asia/Vladivostok") == "15.07.2026 22:00"


class TestRefundsAndNegativeExpenses:
    def test_allocate_by_weights_negative_is_exact_mirror_of_positive(self) -> None:
        weights = {1: 200, 2: 250, 3: 150, 4: 0}
        for amount in (1, 2, 7, 100, 333, 2000_00, 566450):
            pos = allocate_by_weights(expense_id=7, amount_kopecks=amount, weights=weights)
            neg = allocate_by_weights(expense_id=7, amount_kopecks=-amount, weights=weights)
            assert neg == {mid: (-v if v else 0) for mid, v in pos.items()}
            assert sum(neg.values()) == -amount
            assert neg[4] == 0

    def test_zero_amount_rejected(self) -> None:
        with pytest.raises(CalculationError):
            allocate_by_weights(expense_id=1, amount_kopecks=0, weights={1: 100})

        with pytest.raises(CalculationError):
            calculate_trip(
                members=[MemberInfo(1, 101, "A")],
                periods=[MemberPeriod(1, 100, 0, None)],
                expenses=[ExpenseInput(1, 1, 0, 10, SplitMode.BY_FAMILY_AUTO)],
            )

    def test_exact_amounts_sign_mismatch_rejected(self) -> None:
        members = [MemberInfo(1, 101, "A"), MemberInfo(2, 102, "B")]
        periods = [MemberPeriod(1, 100, 0, None), MemberPeriod(2, 100, 0, None)]

        with pytest.raises(CalculationError):
            calculate_trip(
                members=members,
                periods=periods,
                expenses=[
                    ExpenseInput(
                        1,
                        1,
                        -1000_00,
                        10,
                        SplitMode.EXACT_AMOUNTS,
                        shares=(
                            ExpenseShareInput(1, amount_kopecks=500_00),
                            ExpenseShareInput(2, amount_kopecks=-1500_00),
                        ),
                    )
                ],
            )

        with pytest.raises(CalculationError):
            calculate_trip(
                members=members,
                periods=periods,
                expenses=[
                    ExpenseInput(
                        2,
                        1,
                        1000_00,
                        10,
                        SplitMode.EXACT_AMOUNTS,
                        shares=(
                            ExpenseShareInput(1, amount_kopecks=1500_00),
                            ExpenseShareInput(2, amount_kopecks=-500_00),
                        ),
                    )
                ],
            )

    def test_refunds_across_all_four_modes_and_trip5_deposit_case(self) -> None:
        members = [
            MemberInfo(1, 525647970, "Aleksey"),
            MemberInfo(2, 704487378, "Максим"),
            MemberInfo(3, 821961178, "Dmitry"),
        ]
        periods = [
            MemberPeriod(1, 200, 1000, None),  # 2
            MemberPeriod(2, 400, 1000, None),  # 4
            MemberPeriod(3, 400, 1000, None),  # 4
        ]
        expenses = [
            # Apartment paid by Максим: 53 600 RUB
            ExpenseInput(1, 2, 53600_00, 1100, SplitMode.BY_FAMILY_AUTO, description="квартира"),
            # Deposit refund to Максим: -2 000 RUB (auto 2/4/4 -> -400 / -800 / -800)
            ExpenseInput(2, 2, -2000_00, 1200, SplitMode.BY_FAMILY_AUTO, description="депозит квартира"),
            # Selected equal refund: -600 RUB between m1 and m2 -> -300 / -300
            ExpenseInput(
                3,
                1,
                -600_00,
                1300,
                SplitMode.SELECTED,
                shares=(
                    ExpenseShareInput(1, weight_x100=100),
                    ExpenseShareInput(2, weight_x100=100),
                ),
            ),
            # Custom weights refund: -300 RUB (weights 1/2 -> -100 / -200)
            ExpenseInput(
                4,
                3,
                -300_00,
                1400,
                SplitMode.CUSTOM_WEIGHTS,
                shares=(
                    ExpenseShareInput(1, weight_x100=100),
                    ExpenseShareInput(3, weight_x100=200),
                ),
            ),
            # Exact amounts refund: -700 RUB (-500 m2, -200 m3)
            ExpenseInput(
                5,
                2,
                -700_00,
                1500,
                SplitMode.EXACT_AMOUNTS,
                shares=(
                    ExpenseShareInput(2, amount_kopecks=-500_00),
                    ExpenseShareInput(3, amount_kopecks=-200_00),
                ),
            ),
        ]

        calc = calculate_trip(members=members, periods=periods, expenses=expenses)
        assert calc.total_kopecks == 50000_00

        # Verify exact balances:
        # m1: paid -600, share = 10720 - 400 - 300 - 100 = 9920 -> bal -10520
        assert calc.balances[1].paid_kopecks == -600_00
        assert calc.balances[1].share_kopecks == 9920_00
        assert calc.balances[1].balance_kopecks == -10520_00

        # m2: paid 53600 - 2000 - 700 = 50900, share = 21440 - 800 - 300 - 500 = 19840 -> bal +31060
        assert calc.balances[2].paid_kopecks == 50900_00
        assert calc.balances[2].share_kopecks == 19840_00
        assert calc.balances[2].balance_kopecks == 31060_00

        # m3: paid -300, share = 21440 - 800 - 200 - 200 = 20240 -> bal -20540
        assert calc.balances[3].paid_kopecks == -300_00
        assert calc.balances[3].share_kopecks == 20240_00
        assert calc.balances[3].balance_kopecks == -20540_00

        raw = {mid: b.balance_kopecks for mid, b in calc.balances.items()}
        assert sum(raw.values()) == 0
        settled = _apply_transfers(raw, calc.transfers)
        assert all(v == 0 for v in settled.values())

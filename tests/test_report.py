"""Tests for autonomous mobile-responsive balans.html report generation."""

from __future__ import annotations

from backend.calc import ExpenseShareInput, SplitMode
from backend.report import render_balans_html
from backend.repository import TripRepository


async def test_report_is_autonomous_escaped_and_handles_edge_cases(
    repo: TripRepository,
) -> None:
    g = await repo.ensure_group(-101, "Отчёт")
    trip = await repo.create_trip(
        group_id=g.id,
        name='Алтай <2026> & "Друзья"',
        created_by_user_id=1,
        timezone="Asia/Vladivostok",
        start_at=1784116800,
    )
    m1, _ = await repo.join_trip(
        trip_id=trip.id,
        user_id=1,
        display_name="Иван <script>alert(1)</script>",
        persons_x100=200,
        start_at=1784116800,
    )
    m2, _ = await repo.join_trip(
        trip_id=trip.id,
        user_id=2,
        display_name="Мария",
        persons_x100=250,
        start_at=1784116800,
    )
    # m1 leaves at +100, then pays an expense at +200 (inactive payer — legacy KeyError bug!).
    await repo.leave_trip(trip_id=trip.id, user_id=1, end_at=1784116900)
    await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=m1.id,
        created_by_user_id=1,
        amount_kopecks=5000_00,
        description="Шашлык & <b>уголь</b>",
        spent_at=1784117000,
        split_mode=SplitMode.BY_FAMILY_AUTO,
        receipt_photo_file_id="file_id_123",
    )
    await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=m2.id,
        created_by_user_id=2,
        amount_kopecks=1000_50,
        description="Аптека",
        spent_at=1784117100,
        split_mode=SplitMode.EXACT_AMOUNTS,
        shares=(ExpenseShareInput(m1.id, amount_kopecks=1000_50),),
    )

    snapshot, calc = await repo.calculate_trip_by_id(trip.id)
    html_out = render_balans_html(snapshot, calc)

    # No external CDN / fonts / scripts
    assert "http://" not in html_out
    assert "https://" not in html_out
    assert "viewport" in html_out

    # Proper HTML escaping (XSS-safe)
    assert "<script>alert(1)</script>" not in html_out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_out
    assert "Алтай &lt;2026&gt; &amp;" in html_out

    # Key sections present
    assert "Кто кому должен" in html_out
    assert "Итоги по семьям" in html_out
    assert "Детализация трат (2)" in html_out
    assert "чек" in html_out
    assert "Asia/Vladivostok" in html_out
    assert "6 000,50 ₽" in html_out

    # No split-mode badges and no em-dashes in empty cells
    assert "по составу" not in html_out
    assert "выборочно" not in html_out
    assert "точные суммы" not in html_out
    assert ">—<" not in html_out


async def test_report_renders_refund_badge_and_negative_shares(
    repo: TripRepository,
) -> None:
    g = await repo.ensure_group(-102, "Возвраты")
    trip = await repo.create_trip(
        group_id=g.id,
        name="Арсеньев",
        created_by_user_id=1,
        timezone="Asia/Vladivostok",
        start_at=1784116800,
    )
    m1, _ = await repo.join_trip(
        trip_id=trip.id, user_id=1, display_name="Алексей", persons_x100=200, start_at=1784116800
    )
    m2, _ = await repo.join_trip(
        trip_id=trip.id, user_id=2, display_name="Максим", persons_x100=300, start_at=1784116800
    )
    await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=m2.id,
        created_by_user_id=2,
        amount_kopecks=5000_00,
        description="Квартира",
        spent_at=1784116900,
    )
    await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=m2.id,
        created_by_user_id=2,
        amount_kopecks=-1000_00,
        description="Депозит квартира",
        spent_at=1784117000,
    )
    await repo.create_expense(
        trip_id=trip.id,
        payer_member_id=m1.id,
        created_by_user_id=1,
        amount_kopecks=-500_00,
        description="Возврат билета",
        spent_at=1784117100,
        split_mode=SplitMode.EXACT_AMOUNTS,
        shares=(ExpenseShareInput(m1.id, amount_kopecks=-500_00),),
    )

    snapshot, calc = await repo.calculate_trip_by_id(trip.id)
    html_out = render_balans_html(snapshot, calc)

    assert "возврат" in html_out
    assert "-1 000" in html_out
    assert "-400" in html_out
    assert "-600" in html_out
    assert "-500" in html_out
    assert "точно" in html_out
    assert "3 500 ₽" in html_out

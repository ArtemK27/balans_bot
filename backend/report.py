"""Autonomous mobile-responsive HTML report generator (balans.html).

Zero external fonts or CDN dependencies. Strictly integer kopeck formatting.
"""

from __future__ import annotations

import html

from backend.calc import (
    SplitMode,
    TripCalculation,
    format_persons,
    format_rubles,
    format_timestamp,
)
from backend.repository import TripSnapshot

_MODE_LABELS: dict[SplitMode, str] = {
    SplitMode.BY_FAMILY_AUTO: "по составу",
    SplitMode.SELECTED: "выборочно",
    SplitMode.CUSTOM_WEIGHTS: "веса",
    SplitMode.EXACT_AMOUNTS: "точные суммы",
}


def render_balans_html(snapshot: TripSnapshot, calc: TripCalculation) -> str:
    """Render a standalone, mobile-friendly HTML report for a trip."""
    trip = snapshot.trip
    members = snapshot.members
    member_by_id = {m.id: m for m in members}
    alloc_by_expense = {a.expense_id: a for a in calc.expense_allocations}

    trip_title = html.escape(trip.name)
    status_label = "Активная поездка" if trip.status == "active" else "Закрытая поездка"
    start_str = format_timestamp(trip.start_at, trip.timezone)
    end_str = (
        f" — {format_timestamp(trip.end_at, trip.timezone)}"
        if trip.end_at is not None
        else ""
    )

    # Summary cards for balances
    balance_rows_html: list[str] = []
    for m in members:
        bal = calc.balances[m.id]
        cls = "pos" if bal.balance_kopecks > 0 else ("neg" if bal.balance_kopecks < 0 else "zero")
        balance_rows_html.append(
            "<tr>"
            f"<td class='name'>{html.escape(m.display_name)}</td>"
            f"<td class='num'>{html.escape(format_rubles(bal.paid_kopecks))}</td>"
            f"<td class='num'>{html.escape(format_rubles(bal.share_kopecks))}</td>"
            f"<td class='num {cls}'><strong>{html.escape(format_rubles(bal.balance_kopecks, signed=True))}</strong></td>"
            "</tr>"
        )

    # Transfers block
    if calc.transfers:
        transfers_items = "\n".join(
            "<li>"
            f"<span class='from'>{html.escape(member_by_id[t.from_member_id].display_name)}</span>"
            " → "
            f"<span class='to'>{html.escape(member_by_id[t.to_member_id].display_name)}</span>: "
            f"<strong>{html.escape(format_rubles(t.amount_kopecks))}</strong>"
            "</li>"
            for t in calc.transfers
        )
        transfers_html = f"<ul class='transfers'>{transfers_items}</ul>"
    else:
        transfers_html = "<p class='muted'>Все расчёты сведены в ноль — переводов не требуется.</p>"

    # Detailed expense breakdown table
    member_count = len(members)
    header_paid = "".join(
        f"<th rowspan='2'>{html.escape(m.display_name)}</th>" for m in members
    )
    header_shares_top = "".join(
        f"<th colspan='2'>{html.escape(m.display_name)}</th>" for m in members
    )
    header_shares_sub = "<th>Доля</th><th>Сумма</th>" * member_count

    expense_rows: list[str] = []
    for exp in snapshot.expenses:
        alloc = alloc_by_expense[exp.id]
        dt_str = html.escape(format_timestamp(exp.spent_at, trip.timezone))
        desc_safe = html.escape(exp.description)
        is_refund = exp.amount_kopecks < 0
        badge_parts = [f"<span class='badge'>{html.escape(_MODE_LABELS[exp.split_mode])}</span>"]
        if is_refund:
            badge_parts.append("<span class='badge refund'>возврат</span>")
        if exp.receipt_photo_file_id:
            badge_parts.append("<span class='badge receipt'>чек</span>")
        badges = " ".join(badge_parts)

        paid_cells: list[str] = []
        share_cells: list[str] = []
        for m in members:
            if m.id == exp.payer_member_id:
                paid_cls = "num paid pos" if is_refund else "num paid"
                paid_cells.append(
                    f"<td class='{paid_cls}'>{html.escape(format_rubles(exp.amount_kopecks, with_currency=False))}</td>"
                )
            else:
                paid_cells.append("<td class='num empty'>—</td>")

            member_share = alloc.allocations.get(m.id, 0)
            if exp.split_mode == SplitMode.EXACT_AMOUNTS:
                weight_text = "точно" if member_share != 0 else "—"
            else:
                w = alloc.weights_x100.get(m.id, 0)
                weight_text = format_persons(w) if w > 0 else "—"

            share_text = (
                format_rubles(member_share, with_currency=False)
                if member_share != 0
                else "—"
            )
            share_cells.append(
                f"<td class='num weight'>{html.escape(weight_text)}</td>"
                f"<td class='num'>{html.escape(share_text)}</td>"
            )

        expense_rows.append(
            "<tr>"
            f"<td class='date'>{dt_str}</td>"
            f"<td class='desc'>{desc_safe} <div class='badges'>{badges}</div></td>"
            f"{''.join(paid_cells)}"
            f"{''.join(share_cells)}"
            "</tr>"
        )

    if not expense_rows:
        colspan_total = 2 + member_count * 3
        expense_rows.append(
            f"<tr><td colspan='{colspan_total}' class='empty-state'>Трат пока нет</td></tr>"
        )

    footer_paid = "".join(
        f"<th class='num'>{html.escape(format_rubles(calc.balances[m.id].paid_kopecks, with_currency=False))}</th>"
        for m in members
    )
    footer_shares = "".join(
        f"<th></th><th class='num'>{html.escape(format_rubles(calc.balances[m.id].share_kopecks, with_currency=False))}</th>"
        for m in members
    )
    footer_balance = "".join(
        f"<th class='num {'pos' if calc.balances[m.id].balance_kopecks > 0 else ('neg' if calc.balances[m.id].balance_kopecks < 0 else '')}'>"
        f"{html.escape(format_rubles(calc.balances[m.id].balance_kopecks, signed=True, with_currency=False))}</th>"
        for m in members
    )

    detail_section = ""
    if member_count > 0:
        detail_section = f"""
        <section class="card">
            <h2>Детализация трат ({len(snapshot.expenses)})</h2>
            <div class="table-wrap">
                <table class="detail-table">
                    <thead>
                        <tr>
                            <th rowspan="3">Дата</th>
                            <th rowspan="3">Описание</th>
                            <th colspan="{member_count}">Оплатили (₽)</th>
                            <th colspan="{member_count * 2}">Распределение (₽)</th>
                        </tr>
                        <tr>{header_paid}{header_shares_top}</tr>
                        <tr>{header_shares_sub}</tr>
                    </thead>
                    <tbody>
                        {''.join(expense_rows)}
                    </tbody>
                    <tfoot>
                        <tr>
                            <th colspan="2" class="left">Итого</th>
                            {footer_paid}
                            {footer_shares}
                        </tr>
                        <tr>
                            <th colspan="2" class="left">Баланс (+ должны семье, − должна семья)</th>
                            {footer_balance}
                            <th colspan="{member_count * 2}"></th>
                        </tr>
                    </tfoot>
                </table>
            </div>
        </section>
        """

    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Баланс — {trip_title}</title>
<style>
:root {{
    --bg: #f4f6f9;
    --card: #ffffff;
    --text: #1c2430;
    --muted: #64748b;
    --border: #e2e8f0;
    --accent: #3b5bdb;
    --accent-soft: #eef2ff;
    --pos: #15803d;
    --neg: #b91c1c;
}}
* {{ box-sizing: border-box; }}
body {{
    margin: 0;
    padding: 16px;
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif;
    line-height: 1.45;
}}
.container {{ max-width: 1200px; margin: 0 auto; display: flex; flex-direction: column; gap: 16px; }}
header {{
    background: var(--card);
    border-radius: 12px;
    padding: 16px 20px;
    border: 1px solid var(--border);
}}
header h1 {{ margin: 0 0 6px; font-size: 1.35rem; }}
.meta {{ color: var(--muted); font-size: 0.9rem; display: flex; flex-wrap: wrap; gap: 12px; }}
.total-pill {{
    display: inline-block;
    margin-top: 10px;
    padding: 6px 12px;
    border-radius: 999px;
    background: var(--accent-soft);
    color: var(--accent);
    font-weight: 700;
}}
.grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(290px, 1fr)); gap: 16px; }}
.card {{
    background: var(--card);
    border-radius: 12px;
    padding: 16px 20px;
    border: 1px solid var(--border);
}}
.card h2 {{ margin: 0 0 12px; font-size: 1.05rem; }}
.table-wrap {{ width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; }}
table {{ width: 100%; border-collapse: collapse; font-size: 0.9rem; }}
th, td {{ padding: 8px 10px; border-bottom: 1px solid var(--border); white-space: nowrap; }}
.summary-table th {{ text-align: left; color: var(--muted); font-weight: 600; }}
.summary-table th.num {{ text-align: right; }}
.detail-table th {{
    background: var(--accent);
    color: #fff;
    text-align: center;
    border: 1px solid rgba(255,255,255,0.25);
}}
.detail-table tfoot th {{
    background: #eef2f6;
    color: var(--text);
    border: 1px solid var(--border);
}}
.detail-table td {{ border-right: 1px solid var(--border); }}
.detail-table td:last-child {{ border-right: none; }}
.detail-table td.desc {{ white-space: normal; min-width: 180px; }}
.detail-table td.date {{ color: var(--muted); font-size: 0.85rem; }}
.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
.left {{ text-align: left !important; }}
.empty {{ color: #cbd5e1; }}
.weight {{ color: var(--muted); }}
.paid {{ font-weight: 600; }}
.pos {{ color: var(--pos) !important; }}
.neg {{ color: var(--neg) !important; }}
.zero {{ color: var(--muted); }}
.muted {{ color: var(--muted); margin: 0; }}
.transfers {{ margin: 0; padding-left: 20px; display: flex; flex-direction: column; gap: 8px; }}
.badges {{ margin-top: 4px; display: flex; gap: 4px; flex-wrap: wrap; }}
.badge {{
    font-size: 0.72rem;
    padding: 1px 6px;
    border-radius: 6px;
    background: #f1f5f9;
    color: #475569;
}}
.badge.receipt, .badge.refund {{ background: #ecfdf5; color: #047857; }}
.empty-state {{ text-align: center; color: var(--muted); padding: 20px; }}
@media (max-width: 600px) {{
    body {{ padding: 10px; }}
    header, .card {{ padding: 12px 14px; }}
    th, td {{ padding: 6px 8px; font-size: 0.84rem; }}
}}
</style>
</head>
<body>
<div class="container">
    <header>
        <h1>Поездка «{trip_title}»</h1>
        <div class="meta">
            <span>{status_label}</span>
            <span>Начало: {html.escape(start_str)}{html.escape(end_str)}</span>
            <span>Часовой пояс: {html.escape(trip.timezone)}</span>
        </div>
        <div class="total-pill">Всего потрачено: {html.escape(format_rubles(calc.total_kopecks))}</div>
    </header>

    <div class="grid">
        <section class="card">
            <h2>Итоги по семьям</h2>
            <div class="table-wrap">
                <table class="summary-table">
                    <thead>
                        <tr>
                            <th>Семья</th>
                            <th class="num">Оплачено</th>
                            <th class="num">Доля</th>
                            <th class="num">Баланс</th>
                        </tr>
                    </thead>
                    <tbody>
                        {''.join(balance_rows_html) or '<tr><td colspan="4" class="empty-state">Участников нет</td></tr>'}
                    </tbody>
                </table>
            </div>
        </section>

        <section class="card">
            <h2>Кто кому должен</h2>
            {transfers_html}
        </section>
    </div>

    {detail_section}
</div>
</body>
</html>
"""

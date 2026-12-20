"""Legacy v1 -> v2 SQLite migration and automated balance reconciliation CLI.

Usage:
    python -m backend.migrate_v1 \
        --src runtime/legacy_v1_balans.db \
        --dst runtime/balans_v2_prod.db \
        --overwrite
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend.calc import (
    ExpenseInput,
    ExpenseShareInput,
    MemberInfo,
    MemberPeriod,
    SplitMode,
    allocate_expense,
    calculate_trip,
    format_rubles,
    validate_member_periods,
)
from backend.db import Database

LEGACY_INF_END_DATE = 253402214400  # 9999-12-31 sentinel in v1


@dataclass(frozen=True, slots=True)
class MemberReconciliation:
    user_id: int
    display_name: str
    v1_paid_kopecks: int
    v2_paid_kopecks: int
    v1_share_exact_kopecks: Fraction
    v2_share_kopecks: int
    v1_balance_exact_kopecks: Fraction
    v1_balance_float_rub: float
    v2_balance_kopecks: int
    diff_kopecks: float


@dataclass(frozen=True, slots=True)
class TripReconciliation:
    v1_trip_id: int
    v2_trip_id: int
    chat_id: int
    name: str
    status: str
    v1_expense_count: int
    v2_expense_count: int
    v1_total_kopecks: int
    v2_total_kopecks: int
    members: tuple[MemberReconciliation, ...]
    transfers: tuple[tuple[str, str, int], ...]
    errors: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MigrationResult:
    groups_count: int
    trips_count: int
    members_count: int
    periods_count: int
    expenses_count: int
    trip_id_map: dict[int, int]


def _open_readonly(path: Path) -> sqlite3.Connection:
    uri = f"{path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _to_exact_x100(raw_value: float, label: str) -> int:
    val = float(raw_value)
    scaled = round(val * 100)
    if abs(val * 100 - scaled) > 1e-6:
        raise ValueError(f"{label} has more than 2 decimal places: {raw_value!r}")
    return int(scaled)


def _validate_tz(tz_name: str) -> str:
    try:
        ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown IANA timezone: {tz_name!r}") from exc
    return tz_name


async def migrate_v1_to_v2(
    *,
    src_path: Path,
    dst_path: Path,
    migrations_dir: Path,
    timezone_name: str = "Asia/Vladivostok",
    close_active: bool = True,
    overwrite: bool = False,
) -> MigrationResult:
    """Migrate a legacy v1 balans.db into a clean, single-file v2 SQLite database."""
    tz = _validate_tz(timezone_name)
    src = Path(src_path)
    dst = Path(dst_path)

    if not src.is_file():
        raise FileNotFoundError(f"Legacy source DB not found: {src}")

    if dst.exists():
        if not overwrite:
            raise FileExistsError(f"Destination DB already exists (use --overwrite): {dst}")
        for candidate in (dst, Path(f"{dst}-wal"), Path(f"{dst}-shm")):
            if candidate.exists():
                candidate.unlink()
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        for sidecar in (Path(f"{dst}-wal"), Path(f"{dst}-shm")):
            if sidecar.exists():
                sidecar.unlink()

    v1_conn = _open_readonly(src)
    try:
        v1_trips = v1_conn.execute("SELECT * FROM trips ORDER BY id ASC").fetchall()
        v1_members = v1_conn.execute(
            "SELECT * FROM members ORDER BY trip_id ASC, start_date ASC, id ASC"
        ).fetchall()
        v1_spendings = v1_conn.execute(
            "SELECT * FROM spendings ORDER BY trip_id ASC, date ASC, id ASC"
        ).fetchall()
    finally:
        v1_conn.close()

    # Pre-index spendings and members by v1 trip_id.
    members_by_trip: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for m in v1_members:
        members_by_trip[int(m["trip_id"])].append(m)

    spendings_by_trip: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for s in v1_spendings:
        spendings_by_trip[int(s["trip_id"])].append(s)

    db = Database(db_path=dst, migrations_dir=migrations_dir)
    await db.connect()

    now_ts = int(time.time())
    group_id_by_chat: dict[int, int] = {}
    trip_id_map: dict[int, int] = {}
    total_members = 0
    total_periods = 0
    total_expenses = 0

    try:
        async with db.write_transaction() as conn:
            # 1. Groups (distinct chat_ids ordered by earliest trip id).
            chat_earliest_start: dict[int, int] = {}
            ordered_chats: list[int] = []
            for t in v1_trips:
                cid = int(t["chat_id"])
                ts = int(t["start_date"]) if t["start_date"] is not None else now_ts
                if cid not in chat_earliest_start:
                    ordered_chats.append(cid)
                    chat_earliest_start[cid] = ts
                else:
                    chat_earliest_start[cid] = min(chat_earliest_start[cid], ts)

            for cid in ordered_chats:
                cur_g = await conn.execute(
                    """
                    INSERT INTO groups (telegram_chat_id, title, default_timezone, created_at)
                    VALUES (?, '', ?, ?)
                    """,
                    (cid, tz, chat_earliest_start[cid]),
                )
                assert cur_g.lastrowid is not None
                group_id_by_chat[cid] = int(cur_g.lastrowid)

            # 2. Trips, members, periods, and expenses.
            for t in v1_trips:
                v1_tid = int(t["id"])
                cid = int(t["chat_id"])
                group_id = group_id_by_chat[cid]
                start_at = int(t["start_date"]) if t["start_date"] is not None else now_ts
                trip_spends = spendings_by_trip.get(v1_tid, [])

                is_active_v1 = int(t["active"]) != 0
                if is_active_v1 and not close_active:
                    status = "active"
                    end_at: int | None = None
                    inactivity_reminded_at: int | None = now_ts
                else:
                    status = "closed"
                    if t["end_date"] is not None:
                        end_at = max(start_at, int(t["end_date"]))
                    elif trip_spends:
                        max_spend_ts = max(int(s["date"]) for s in trip_spends)
                        end_at = max(start_at, max_spend_ts)
                    else:
                        end_at = start_at
                    inactivity_reminded_at = None

                cur_t = await conn.execute(
                    """
                    INSERT INTO trips (
                        group_id, name, status, timezone, created_by_user_id,
                        start_at, end_at, inactivity_reminder_days, inactivity_reminded_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, 5, ?)
                    """,
                    (
                        group_id,
                        str(t["name"]).strip() or f"Поездка #{v1_tid}",
                        status,
                        tz,
                        int(t["owner"]),
                        start_at,
                        end_at,
                        inactivity_reminded_at,
                    ),
                )
                assert cur_t.lastrowid is not None
                v2_tid = int(cur_t.lastrowid)
                trip_id_map[v1_tid] = v2_tid

                # Group v1 member rows by user_id (supporting multi-period histories).
                rows_by_uid: dict[int, list[sqlite3.Row]] = defaultdict(list)
                for m in members_by_trip.get(v1_tid, []):
                    rows_by_uid[int(m["user_id"])].append(m)

                member_id_by_uid: dict[int, int] = {}
                trip_periods: list[MemberPeriod] = []

                for uid, m_rows in rows_by_uid.items():
                    display_name = ""
                    for mr in m_rows:
                        cand = str(mr["name"] or "").strip()
                        if cand:
                            display_name = cand
                    if not display_name:
                        display_name = f"User {uid}"

                    created_at = min(int(mr["start_date"]) for mr in m_rows)
                    cur_m = await conn.execute(
                        """
                        INSERT INTO trip_members (trip_id, user_id, display_name, created_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (v2_tid, uid, display_name, created_at),
                    )
                    assert cur_m.lastrowid is not None
                    v2_mid = int(cur_m.lastrowid)
                    member_id_by_uid[uid] = v2_mid
                    total_members += 1

                    member_periods: list[MemberPeriod] = []
                    for mr in m_rows:
                        persons_x100 = _to_exact_x100(
                            mr["persons"], f"members.id={mr['id']} persons"
                        )
                        if persons_x100 <= 0:
                            raise ValueError(
                                f"Invalid persons_x100={persons_x100} for members.id={mr['id']}"
                            )
                        p_start = int(mr["start_date"])
                        raw_end = mr["end_date"]
                        p_end = (
                            None
                            if raw_end is None or int(raw_end) >= LEGACY_INF_END_DATE
                            else int(raw_end)
                        )
                        member_periods.append(
                            MemberPeriod(
                                member_id=v2_mid,
                                persons_x100=persons_x100,
                                start_at=p_start,
                                end_at=p_end,
                            )
                        )

                    validate_member_periods(member_periods)
                    for mp in member_periods:
                        await conn.execute(
                            """
                            INSERT INTO member_periods (trip_member_id, persons_x100, start_at, end_at)
                            VALUES (?, ?, ?, ?)
                            """,
                            (mp.member_id, mp.persons_x100, mp.start_at, mp.end_at),
                        )
                        total_periods += 1
                    trip_periods.extend(member_periods)

                known_member_ids = set(member_id_by_uid.values())

                # Spendings -> expenses (+ expense_shares for custom distribution).
                for s in trip_spends:
                    v1_sid = int(s["id"])
                    uid = int(s["user_id"])
                    if uid not in member_id_by_uid:
                        raise ValueError(
                            f"Spending id={v1_sid} references user_id={uid} not in trip {v1_tid}"
                        )
                    payer_mid = member_id_by_uid[uid]
                    amount_kopecks = _to_exact_x100(s["sum"], f"spendings.id={v1_sid} sum")
                    if amount_kopecks == 0:
                        raise ValueError(f"Spending id={v1_sid} has zero sum")

                    spent_at = int(s["date"])
                    desc = str(s["description"] or "").strip() or "Без описания"
                    raw_dist = (s["distribution"] or "").strip()

                    shares: list[ExpenseShareInput] = []
                    if raw_dist:
                        dist_items = json.loads(raw_dist)
                        if not isinstance(dist_items, list) or not dist_items:
                            raise ValueError(f"Invalid distribution JSON in spendings.id={v1_sid}")
                        split_mode = SplitMode.CUSTOM_WEIGHTS
                        for item in dist_items:
                            item_uid = int(item["user_id"])
                            if item_uid not in member_id_by_uid:
                                raise ValueError(
                                    f"Distribution in spendings.id={v1_sid} references unknown user_id={item_uid}"
                                )
                            w_x100 = _to_exact_x100(
                                item["persons"],
                                f"spendings.id={v1_sid} distribution user_id={item_uid}",
                            )
                            if w_x100 < 0:
                                raise ValueError(
                                    f"Negative weight in spendings.id={v1_sid}: {w_x100}"
                                )
                            shares.append(
                                ExpenseShareInput(
                                    member_id=member_id_by_uid[item_uid],
                                    weight_x100=w_x100,
                                )
                            )
                    else:
                        split_mode = SplitMode.BY_FAMILY_AUTO

                    # Validate every expense with the exact v2 calculation engine before writing.
                    allocate_expense(
                        ExpenseInput(
                            expense_id=v1_sid,
                            payer_member_id=payer_mid,
                            amount_kopecks=amount_kopecks,
                            spent_at=spent_at,
                            split_mode=split_mode,
                            shares=tuple(shares),
                            description=desc,
                        ),
                        trip_periods,
                        known_member_ids=known_member_ids,
                    )

                    cur_e = await conn.execute(
                        """
                        INSERT INTO expenses (
                            trip_id, payer_member_id, created_by_user_id,
                            amount_kopecks, description, spent_at, split_mode,
                            needs_review, version, created_at, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, 0, 1, ?, ?)
                        """,
                        (
                            v2_tid,
                            payer_mid,
                            uid,
                            amount_kopecks,
                            desc,
                            spent_at,
                            split_mode.value,
                            spent_at,
                            spent_at,
                        ),
                    )
                    assert cur_e.lastrowid is not None
                    v2_eid = int(cur_e.lastrowid)
                    total_expenses += 1

                    if split_mode != SplitMode.BY_FAMILY_AUTO:
                        for sh in shares:
                            await conn.execute(
                                """
                                INSERT INTO expense_shares (
                                    expense_id, trip_member_id, weight_x100, amount_kopecks
                                )
                                VALUES (?, ?, ?, ?)
                                """,
                                (v2_eid, sh.member_id, sh.weight_x100, sh.amount_kopecks),
                            )
    finally:
        await db.close()

    # Finalize as a clean, self-contained single file (no -wal/-shm sidecars).
    fin = sqlite3.connect(dst)
    try:
        fin.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        fin.execute("PRAGMA journal_mode=DELETE;")
        integrity = fin.execute("PRAGMA integrity_check;").fetchall()
        if integrity != [("ok",)]:
            raise RuntimeError(f"Integrity check failed on {dst}: {integrity}")
        fk_check = fin.execute("PRAGMA foreign_key_check;").fetchall()
        if fk_check:
            raise RuntimeError(f"Foreign key check failed on {dst}: {fk_check}")
    finally:
        fin.close()

    return MigrationResult(
        groups_count=len(group_id_by_chat),
        trips_count=len(trip_id_map),
        members_count=total_members,
        periods_count=total_periods,
        expenses_count=total_expenses,
        trip_id_map=trip_id_map,
    )


def _compute_v1_trip_reference(
    v1_conn: sqlite3.Connection,
    v1_trip_id: int,
    chat_id: int,
) -> tuple[int, int, dict[int, int], dict[int, Fraction], dict[int, float]]:
    """Compute exact Fraction and legacy float balances using exact balans.py v1 semantics."""
    member_rows = v1_conn.execute(
        "SELECT * FROM members WHERE chat_id = ? AND trip_id = ? ORDER BY user_id, start_date",
        (chat_id, v1_trip_id),
    ).fetchall()
    spends = v1_conn.execute(
        "SELECT * FROM spendings WHERE chat_id = ? AND trip_id = ? ORDER BY date, id",
        (chat_id, v1_trip_id),
    ).fetchall()

    paid_kopecks: dict[int, int] = {int(m["user_id"]): 0 for m in member_rows}
    share_exact: dict[int, Fraction] = {int(m["user_id"]): Fraction(0) for m in member_rows}
    bal_float_rub: dict[int, float] = {int(m["user_id"]): 0.0 for m in member_rows}
    total_kopecks = 0

    for sp in spends:
        uid = int(sp["user_id"])
        amt_kop = _to_exact_x100(sp["sum"], f"spendings.id={sp['id']} sum")
        amt_float = float(sp["sum"])
        total_kopecks += amt_kop
        paid_kopecks[uid] += amt_kop
        bal_float_rub[uid] += amt_float

        if sp["distribution"]:
            dist = json.loads(sp["distribution"])
            weights_x100 = {
                int(item["user_id"]): _to_exact_x100(item["persons"], "dist persons")
                for item in dist
            }
            weights_float = {int(item["user_id"]): float(item["persons"]) for item in dist}
        else:
            active_rows = v1_conn.execute(
                """
                SELECT * FROM members
                WHERE chat_id = ? AND trip_id = ? AND ? BETWEEN start_date AND end_date
                """,
                (chat_id, v1_trip_id, int(sp["date"])),
            ).fetchall()
            weights_x100 = {
                int(m["user_id"]): _to_exact_x100(m["persons"], "member persons")
                for m in active_rows
            }
            weights_float = {int(m["user_id"]): float(m["persons"]) for m in active_rows}

        total_w_x100 = sum(weights_x100.values())
        total_w_float = sum(weights_float.values())
        for m_uid, w_x100 in weights_x100.items():
            share_exact[m_uid] += Fraction(amt_kop * w_x100, total_w_x100)
        for m_uid, w_f in weights_float.items():
            bal_float_rub[m_uid] -= amt_float / total_w_float * w_f

    return len(spends), total_kopecks, paid_kopecks, share_exact, bal_float_rub


def verify_migration(
    *,
    src_path: Path,
    dst_path: Path,
    trip_id_map: dict[int, int] | None = None,
) -> list[TripReconciliation]:
    """Read-only reconciliation comparing every trip in legacy v1 DB against migrated v2 DB."""
    v1_conn = _open_readonly(src_path)
    v2_conn = _open_readonly(dst_path)

    try:
        integrity = [tuple(r) for r in v2_conn.execute("PRAGMA integrity_check;").fetchall()]
        if integrity != [("ok",)]:
            raise RuntimeError(f"v2 PRAGMA integrity_check failed: {integrity}")
        fk_issues = v2_conn.execute("PRAGMA foreign_key_check;").fetchall()
        if fk_issues:
            raise RuntimeError(f"v2 PRAGMA foreign_key_check failed: {fk_issues}")

        v1_trips = v1_conn.execute("SELECT * FROM trips ORDER BY id ASC").fetchall()
        v2_trips = v2_conn.execute(
            """
            SELECT t.*, g.telegram_chat_id
            FROM trips t
            JOIN groups g ON g.id = t.group_id
            ORDER BY t.id ASC
            """
        ).fetchall()

        if trip_id_map is None:
            if len(v1_trips) != len(v2_trips):
                raise RuntimeError(
                    f"Trip count mismatch: v1={len(v1_trips)}, v2={len(v2_trips)}"
                )
            trip_id_map = {
                int(t1["id"]): int(t2["id"]) for t1, t2 in zip(v1_trips, v2_trips, strict=True)
            }

        v2_trip_by_id = {int(t["id"]): t for t in v2_trips}
        reports: list[TripReconciliation] = []

        for t1 in v1_trips:
            v1_tid = int(t1["id"])
            v2_tid = trip_id_map[v1_tid]
            t2 = v2_trip_by_id[v2_tid]
            chat_id = int(t1["chat_id"])
            errors: list[str] = []

            if int(t2["telegram_chat_id"]) != chat_id:
                errors.append(
                    f"chat_id mismatch: v1={chat_id}, v2={int(t2['telegram_chat_id'])}"
                )

            v1_cnt, v1_total, v1_paid, v1_share_exact, v1_bal_float = (
                _compute_v1_trip_reference(v1_conn, v1_tid, chat_id)
            )

            # Load v2 trip snapshot read-only and run official calculate_trip().
            m_rows = v2_conn.execute(
                "SELECT * FROM trip_members WHERE trip_id = ? ORDER BY id ASC",
                (v2_tid,),
            ).fetchall()
            members_info = [
                MemberInfo(
                    member_id=int(m["id"]),
                    user_id=int(m["user_id"]),
                    display_name=str(m["display_name"]),
                )
                for m in m_rows
            ]
            member_name_by_id = {m.member_id: m.display_name for m in members_info}

            p_rows = v2_conn.execute(
                """
                SELECT mp.trip_member_id, mp.persons_x100, mp.start_at, mp.end_at
                FROM member_periods mp
                JOIN trip_members tm ON tm.id = mp.trip_member_id
                WHERE tm.trip_id = ?
                ORDER BY mp.trip_member_id, mp.start_at
                """,
                (v2_tid,),
            ).fetchall()
            periods = [
                MemberPeriod(
                    member_id=int(p["trip_member_id"]),
                    persons_x100=int(p["persons_x100"]),
                    start_at=int(p["start_at"]),
                    end_at=int(p["end_at"]) if p["end_at"] is not None else None,
                )
                for p in p_rows
            ]

            e_rows = v2_conn.execute(
                """
                SELECT * FROM expenses
                WHERE trip_id = ? AND deleted_at IS NULL
                ORDER BY spent_at ASC, id ASC
                """,
                (v2_tid,),
            ).fetchall()
            s_rows = v2_conn.execute(
                """
                SELECT es.expense_id, es.trip_member_id, es.weight_x100, es.amount_kopecks
                FROM expense_shares es
                JOIN expenses e ON e.id = es.expense_id
                WHERE e.trip_id = ? AND e.deleted_at IS NULL
                ORDER BY es.expense_id, es.trip_member_id
                """,
                (v2_tid,),
            ).fetchall()
            shares_by_exp: dict[int, list[ExpenseShareInput]] = defaultdict(list)
            for sr in s_rows:
                shares_by_exp[int(sr["expense_id"])].append(
                    ExpenseShareInput(
                        member_id=int(sr["trip_member_id"]),
                        weight_x100=(
                            int(sr["weight_x100"]) if sr["weight_x100"] is not None else None
                        ),
                        amount_kopecks=(
                            int(sr["amount_kopecks"])
                            if sr["amount_kopecks"] is not None
                            else None
                        ),
                    )
                )

            expenses_input = [
                ExpenseInput(
                    expense_id=int(e["id"]),
                    payer_member_id=int(e["payer_member_id"]),
                    amount_kopecks=int(e["amount_kopecks"]),
                    spent_at=int(e["spent_at"]),
                    split_mode=SplitMode(str(e["split_mode"])),
                    shares=tuple(shares_by_exp.get(int(e["id"]), ())),
                    description=str(e["description"]),
                )
                for e in e_rows
            ]

            calc = calculate_trip(
                members=members_info,
                periods=periods,
                expenses=expenses_input,
            )

            if v1_cnt != len(expenses_input):
                errors.append(f"expense count mismatch: v1={v1_cnt}, v2={len(expenses_input)}")
            if v1_total != calc.total_kopecks:
                errors.append(f"total mismatch: v1={v1_total}, v2={calc.total_kopecks}")

            balance_sum = sum(b.balance_kopecks for b in calc.balances.values())
            if balance_sum != 0:
                errors.append(f"v2 balance sum is non-zero: {balance_sum}")

            # Verify transfers settle balances to exactly 0.
            settled = {mid: b.balance_kopecks for mid, b in calc.balances.items()}
            for tr in calc.transfers:
                settled[tr.from_member_id] += tr.amount_kopecks
                settled[tr.to_member_id] -= tr.amount_kopecks
            if any(v != 0 for v in settled.values()):
                errors.append(f"transfers do not settle to zero: {settled}")

            # Largest Remainder can differ from exact unrounded rational by < 1 kopeck per expense.
            max_rounding_kopecks = max(1, len(expenses_input))
            member_recs: list[MemberReconciliation] = []
            for m in members_info:
                b2 = calc.balances[m.member_id]
                p1 = v1_paid.get(m.user_id, 0)
                sh1 = v1_share_exact.get(m.user_id, Fraction(0))
                bal1_exact = Fraction(p1) - sh1
                bal1_float = v1_bal_float.get(m.user_id, 0.0)
                diff_kop = float(b2.balance_kopecks - bal1_exact)

                if p1 != b2.paid_kopecks:
                    errors.append(
                        f"paid mismatch for {m.display_name}: v1={p1}, v2={b2.paid_kopecks}"
                    )
                if abs(diff_kop) > max_rounding_kopecks:
                    errors.append(
                        f"balance diff too large for {m.display_name}: {diff_kop:.2f} kop "
                        f"(limit {max_rounding_kopecks} kop)"
                    )

                member_recs.append(
                    MemberReconciliation(
                        user_id=m.user_id,
                        display_name=m.display_name,
                        v1_paid_kopecks=p1,
                        v2_paid_kopecks=b2.paid_kopecks,
                        v1_share_exact_kopecks=sh1,
                        v2_share_kopecks=b2.share_kopecks,
                        v1_balance_exact_kopecks=bal1_exact,
                        v1_balance_float_rub=bal1_float,
                        v2_balance_kopecks=b2.balance_kopecks,
                        diff_kopecks=diff_kop,
                    )
                )

            transfers_named = tuple(
                (
                    member_name_by_id[tr.from_member_id],
                    member_name_by_id[tr.to_member_id],
                    tr.amount_kopecks,
                )
                for tr in calc.transfers
            )

            reports.append(
                TripReconciliation(
                    v1_trip_id=v1_tid,
                    v2_trip_id=v2_tid,
                    chat_id=chat_id,
                    name=str(t2["name"]),
                    status=str(t2["status"]),
                    v1_expense_count=v1_cnt,
                    v2_expense_count=len(expenses_input),
                    v1_total_kopecks=v1_total,
                    v2_total_kopecks=calc.total_kopecks,
                    members=tuple(member_recs),
                    transfers=transfers_named,
                    errors=tuple(errors),
                )
            )

        return reports
    finally:
        v1_conn.close()
        v2_conn.close()


def format_reconciliation_report(reports: list[TripReconciliation]) -> str:
    """Format a human-readable v1 vs v2 reconciliation summary."""
    lines: list[str] = []
    for rep in reports:
        ok_mark = "OK" if not rep.errors else f"FAIL ({len(rep.errors)})"
        lines.append(
            f"=== Trip v1#{rep.v1_trip_id} -> v2#{rep.v2_trip_id}: {rep.name!r} "
            f"[chat={rep.chat_id}, status={rep.status}] [{ok_mark}] ==="
        )
        lines.append(
            f"  Expenses: v1={rep.v1_expense_count}, v2={rep.v2_expense_count} | "
            f"Total: v1={format_rubles(rep.v1_total_kopecks)}, "
            f"v2={format_rubles(rep.v2_total_kopecks)}"
        )
        for m in rep.members:
            v1_bal_str = f"{m.v1_balance_float_rub:+.2f} ₽"
            v2_bal_str = format_rubles(m.v2_balance_kopecks, signed=True)
            lines.append(
                f"  - {m.display_name} (uid={m.user_id}): "
                f"paid={format_rubles(m.v2_paid_kopecks)} | "
                f"v1={v1_bal_str} vs v2={v2_bal_str} "
                f"(diff={m.diff_kopecks:+.2f} kop)"
            )
        if rep.transfers:
            tr_str = ", ".join(
                f"{src} -> {dst}: {format_rubles(amt)}" for src, dst, amt in rep.transfers
            )
            lines.append(f"  Transfers (v2): {tr_str}")
        else:
            lines.append("  Transfers (v2): none (all zero)")
        for err in rep.errors:
            lines.append(f"  ERROR: {err}")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    project_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Migrate legacy balans_bot v1 SQLite database to v2 and verify balances."
    )
    parser.add_argument("--src", type=Path, required=True, help="Path to legacy v1 balans.db")
    parser.add_argument("--dst", type=Path, required=True, help="Path to output v2 balans.db")
    parser.add_argument(
        "--timezone",
        default="Asia/Vladivostok",
        help="Default IANA timezone for migrated groups and trips (default: Asia/Vladivostok)",
    )
    parser.add_argument(
        "--keep-active",
        action="store_true",
        help="Keep active=1 trips open instead of closing them at last spending timestamp",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite destination DB if it already exists",
    )
    parser.add_argument(
        "--migrations-dir",
        type=Path,
        default=project_root / "migrations",
        help="Directory containing v2 SQL migration files",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    result = asyncio.run(
        migrate_v1_to_v2(
            src_path=args.src,
            dst_path=args.dst,
            migrations_dir=args.migrations_dir,
            timezone_name=args.timezone,
            close_active=not args.keep_active,
            overwrite=args.overwrite,
        )
    )
    print(
        f"Migrated: groups={result.groups_count}, trips={result.trips_count}, "
        f"members={result.members_count}, periods={result.periods_count}, "
        f"expenses={result.expenses_count}"
    )

    reports = verify_migration(
        src_path=args.src,
        dst_path=args.dst,
        trip_id_map=result.trip_id_map,
    )
    print(format_reconciliation_report(reports))

    has_errors = any(rep.errors for rep in reports)
    if has_errors:
        print("RECONCILIATION FAILED", file=sys.stderr)
        return 1
    print("RECONCILIATION PASSED: all trips verified with 0 errors.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

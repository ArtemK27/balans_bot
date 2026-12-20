import type {
  BootstrapResponse,
  CreateExpenseRequest,
  CreateTripRequest,
  ExpenseDTO,
  JoinTripRequest,
  MemberDTO,
  MyGroupsResponse,
  PeriodDTO,
  SplitMode,
  TransferDTO,
  TripDetailResponse,
  TripSummaryDTO,
  UpdateExpenseRequest,
  UpdateMemberRequest,
  UpdateTripRequest,
} from "./types";
import { activeWeightsAt, allocateByWeights } from "./utils/money";

const TZ = "Asia/Vladivostok";

interface StoredExpense {
  id: number;
  trip_id: number;
  payer_member_id: number;
  created_by_user_id: number;
  amount_kopecks: number;
  description: string;
  spent_at: number;
  split_mode: SplitMode;
  version: number;
  shares: Array<{
    member_id: number;
    weight_x100: number | null;
    amount_kopecks: number | null;
  }>;
  has_receipt_photo: boolean;
  needs_review: boolean;
}

interface StoredMember {
  id: number;
  user_id: number;
  display_name: string;
  periods_version: number;
  periods: PeriodDTO[];
}

interface StoredTrip {
  summary: TripSummaryDTO;
  members: StoredMember[];
  expenses: StoredExpense[];
}

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function isActiveNow(member: StoredMember, now: number): PeriodDTO | null {
  for (const period of member.periods) {
    if (period.start_at <= now && (period.end_at === null || now < period.end_at)) {
      return period;
    }
  }
  return null;
}

function buildTransfers(members: MemberDTO[]): TransferDTO[] {
  const debtors = members
    .filter((m) => m.balance_kopecks < 0)
    .map((m) => ({ id: m.id, name: m.display_name, left: -m.balance_kopecks }))
    .sort((a, b) => b.left - a.left || a.id - b.id);

  const creditors = members
    .filter((m) => m.balance_kopecks > 0)
    .map((m) => ({ id: m.id, name: m.display_name, left: m.balance_kopecks }))
    .sort((a, b) => b.left - a.left || a.id - b.id);

  const transfers: TransferDTO[] = [];
  let i = 0;
  let j = 0;

  while (i < debtors.length && j < creditors.length) {
    const amount = Math.min(debtors[i].left, creditors[j].left);
    if (amount > 0) {
      transfers.push({
        from_member_id: debtors[i].id,
        from_name: debtors[i].name,
        to_member_id: creditors[j].id,
        to_name: creditors[j].name,
        amount_kopecks: amount,
      });
    }
    debtors[i].left -= amount;
    creditors[j].left -= amount;
    if (debtors[i].left === 0) i += 1;
    if (creditors[j].left === 0) j += 1;
  }

  return transfers;
}

function computeTripDetail(
  stored: StoredTrip,
  viewerUserId: number,
  isAdmin: boolean,
): TripDetailResponse {
  const now = Math.floor(Date.now() / 1000);
  const memberById = new Map(stored.members.map((m) => [m.id, m]));
  const nameByUserId = new Map(stored.members.map((m) => [m.user_id, m.display_name]));

  const baseMembers: MemberDTO[] = stored.members.map((m) => {
    const activePeriod = isActiveNow(m, now);
    return {
      id: m.id,
      user_id: m.user_id,
      display_name: m.display_name,
      is_active: activePeriod !== null,
      current_persons_x100: activePeriod?.persons_x100 ?? null,
      periods_version: m.periods_version,
      periods: m.periods,
      paid_kopecks: 0,
      share_kopecks: 0,
      balance_kopecks: 0,
    };
  });

  const paid = new Map<number, number>();
  const share = new Map<number, number>();
  let total = 0;

  const expenses: ExpenseDTO[] = stored.expenses.map((exp) => {
    total += exp.amount_kopecks;
    paid.set(exp.payer_member_id, (paid.get(exp.payer_member_id) ?? 0) + exp.amount_kopecks);

    const weights: Record<number, number> = {};
    let allocations: Record<number, number> = {};

    if (exp.split_mode === "by_family_auto") {
      Object.assign(weights, activeWeightsAt(baseMembers, exp.spent_at));
      if (Object.keys(weights).length > 0) {
        allocations = allocateByWeights(exp.amount_kopecks, weights, exp.id);
      }
    } else if (exp.split_mode === "exact_amounts") {
      for (const s of exp.shares) {
        if (s.amount_kopecks != null && s.amount_kopecks !== 0) {
          allocations[s.member_id] = s.amount_kopecks;
        }
      }
    } else {
      for (const s of exp.shares) {
        if (s.weight_x100 != null && s.weight_x100 > 0) {
          weights[s.member_id] = s.weight_x100;
        }
      }
      if (Object.keys(weights).length > 0) {
        allocations = allocateByWeights(exp.amount_kopecks, weights, exp.id);
      }
    }

    for (const [memberIdStr, amount] of Object.entries(allocations)) {
      const memberId = Number(memberIdStr);
      share.set(memberId, (share.get(memberId) ?? 0) + amount);
    }

    return {
      id: exp.id,
      trip_id: exp.trip_id,
      payer_member_id: exp.payer_member_id,
      payer_name: memberById.get(exp.payer_member_id)?.display_name ?? "Участник",
      created_by_user_id: exp.created_by_user_id,
      creator_name: nameByUserId.get(exp.created_by_user_id) ?? "Участник",
      amount_kopecks: exp.amount_kopecks,
      description: exp.description,
      spent_at: exp.spent_at,
      split_mode: exp.split_mode,
      version: exp.version,
      shares: exp.shares,
      allocations,
      weights_x100: weights,
      has_receipt_photo: exp.has_receipt_photo,
      can_edit:
        stored.summary.status === "active" &&
        (isAdmin || exp.created_by_user_id === viewerUserId),
      needs_review: exp.needs_review,
    };
  });

  const members: MemberDTO[] = baseMembers.map((m) => {
    const p = paid.get(m.id) ?? 0;
    const s = share.get(m.id) ?? 0;
    return {
      ...m,
      paid_kopecks: p,
      share_kopecks: s,
      balance_kopecks: p - s,
    };
  });

  const viewerMember = members.find((m) => m.user_id === viewerUserId) ?? null;

  return {
    trip: stored.summary,
    viewer_member_id: viewerMember?.id ?? null,
    viewer_is_active: viewerMember?.is_active ?? false,
    total_kopecks: total,
    members,
    expenses,
    transfers: buildTransfers(members),
  };
}

function applyPreviewTheme(mode: "dark" | "light"): void {
  document.documentElement.classList.add("dev-preview");
  document.documentElement.dataset.theme = mode;

  const style = document.createElement("style");
  style.id = "dev-preview-style";

  const themeVars =
    mode === "dark"
      ? `
    :root {
      color-scheme: dark;
      --tg-theme-bg-color: #17212b;
      --tg-theme-secondary-bg-color: #101821;
      --tg-theme-section-bg-color: #1c2733;
      --tg-theme-text-color: #e8eef5;
      --tg-theme-hint-color: #8b9bad;
      --tg-theme-subtitle-text-color: #8b9bad;
      --tg-theme-button-color: #2ea6ff;
      --tg-theme-button-text-color: #ffffff;
      --tg-theme-accent-text-color: #6ab3f3;
      --tg-theme-link-color: #6ab3f3;
      --tg-theme-section-header-text-color: #6ab3f3;
      --tg-theme-destructive-text-color: #ef6f77;
      --tg-theme-bottom-bar-bg-color: #17212b;
      --tg-theme-header-bg-color: #17212b;
    }
  `
      : `
    :root {
      color-scheme: light;
      --tg-theme-bg-color: #ffffff;
      --tg-theme-secondary-bg-color: #f1f4f8;
      --tg-theme-section-bg-color: #ffffff;
      --tg-theme-text-color: #192331;
      --tg-theme-hint-color: #707579;
      --tg-theme-subtitle-text-color: #707579;
      --tg-theme-button-color: #1677d2;
      --tg-theme-button-text-color: #ffffff;
      --tg-theme-accent-text-color: #126dc2;
      --tg-theme-link-color: #126dc2;
      --tg-theme-section-header-text-color: #126dc2;
      --tg-theme-destructive-text-color: #c73643;
      --tg-theme-bottom-bar-bg-color: #ffffff;
      --tg-theme-header-bg-color: #ffffff;
    }
  `;

  style.textContent = `
    ${themeVars}
    html.dev-preview {
      --page-padding: 12px;
      --nav-height: 68px;
    }
    html.dev-preview .screen,
    html.dev-preview .page {
      gap: 20px;
      padding-top: 12px;
    }
    html.dev-preview .card:not(.card-flat) {
      padding: 13px 14px;
    }
    html.dev-preview .cards-list > .card {
      padding: 9px 12px;
    }
    html.dev-preview .hero-card {
      padding: 14px 16px;
    }
    html.dev-preview .sticky-actions {
      border-radius: 0;
    }
    @media (min-width: 500px) {
      html.dev-preview {
        background: ${mode === "dark" ? "#090e14" : "#dde3ec"};
      }
      html.dev-preview body {
        max-width: 390px;
        margin-inline: auto;
        box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.08), 0 16px 48px rgba(0, 0, 0, 0.45);
      }
      html.dev-preview .bottom-nav {
        max-width: 390px;
        margin-inline: auto;
        padding-inline: 12px;
      }
    }
  `;

  document.head.appendChild(style);
}

export function maybeEnableDevPreview(): boolean {
  const params = new URLSearchParams(window.location.search);
  const preview = params.get("preview");

  if (!preview) {
    return false;
  }

  const theme = preview === "light" ? "light" : "dark";
  applyPreviewTheme(theme);

  const viewerUserId = 101;
  const isAdmin = params.get("role") !== "member";
  const viewerJoined = params.get("joined") !== "0";
  const emptyActive = params.get("empty") === "1";

  // 13.12.2026 19:20+10:00 (Asia/Vladivostok) = 1797153600
  const tripStart = 1797153600;
  let nextExpenseId = 100;
  let nextPeriodId = 200;
  let nextTripId = 10;

  const trips = new Map<number, StoredTrip>([
    [
      1,
      {
        summary: {
          id: 1,
          name: "тест",
          status: "active",
          timezone: TZ,
          start_at: tripStart,
          end_at: null,
          inactivity_reminder_days: 5,
        },
        members: [
          ...(viewerJoined
            ? [
                {
                  id: 1,
                  user_id: 101,
                  display_name: "Артём",
                  periods_version: 1,
                  periods: [
                    { id: 1, persons_x100: 200, start_at: tripStart, end_at: null },
                  ],
                },
              ]
            : []),
          {
            id: 2,
            user_id: 102,
            display_name: "Елена Кочеткова",
            periods_version: 1,
            periods: [{ id: 2, persons_x100: 300, start_at: tripStart, end_at: null }],
          },
          {
            id: 3,
            user_id: 103,
            display_name: "Aleksey Kochetkov",
            periods_version: 1,
            periods: [{ id: 3, persons_x100: 200, start_at: tripStart, end_at: null }],
          },
        ],
        expenses: [
          {
            id: 1,
            trip_id: 1,
            payer_member_id: 3,
            created_by_user_id: 103,
            amount_kopecks: 2_000_000,
            description: "отель",
            spent_at: tripStart + 12 * 60,
            split_mode: "by_family_auto",
            version: 1,
            shares: [],
            has_receipt_photo: false,
            needs_review: false,
          },
          {
            id: 2,
            trip_id: 1,
            payer_member_id: 2,
            created_by_user_id: 102,
            amount_kopecks: 534_300,
            description: "морепродукты (уточнить доли)",
            spent_at: tripStart + 9 * 60,
            split_mode: "by_family_auto",
            version: 1,
            shares: [],
            has_receipt_photo: false,
            needs_review: true,
          },
          {
            id: 3,
            trip_id: 1,
            payer_member_id: 3,
            created_by_user_id: 101,
            amount_kopecks: 155_000,
            description: "шашлык и алкоголь на Артёма и Лёшу",
            spent_at: tripStart + 8 * 60,
            split_mode: "selected",
            version: 1,
            shares: [
              { member_id: 1, weight_x100: 200, amount_kopecks: null },
              { member_id: 3, weight_x100: 200, amount_kopecks: null },
            ],
            has_receipt_photo: true,
            needs_review: true,
          },
          {
            id: 4,
            trip_id: 1,
            payer_member_id: 1,
            created_by_user_id: 101,
            amount_kopecks: 556_800,
            description: "продукты",
            spent_at: tripStart + 7 * 60,
            split_mode: "by_family_auto",
            version: 1,
            shares: [],
            has_receipt_photo: false,
            needs_review: false,
          },
        ],
      },
    ],
    [
      2,
      {
        summary: {
          id: 2,
          name: "Ливадия · выходные",
          status: "closed",
          timezone: TZ,
          start_at: tripStart - 10 * 86400,
          end_at: tripStart - 8 * 86400,
          inactivity_reminder_days: 5,
        },
        members: [
          {
            id: 11,
            user_id: 101,
            display_name: "Артём",
            periods_version: 1,
            periods: [
              {
                id: 11,
                persons_x100: 200,
                start_at: tripStart - 10 * 86400,
                end_at: tripStart - 8 * 86400,
              },
            ],
          },
          {
            id: 12,
            user_id: 102,
            display_name: "Елена Кочеткова",
            periods_version: 1,
            periods: [
              {
                id: 12,
                persons_x100: 300,
                start_at: tripStart - 10 * 86400,
                end_at: tripStart - 8 * 86400,
              },
            ],
          },
          {
            id: 13,
            user_id: 103,
            display_name: "Aleksey Kochetkov",
            periods_version: 1,
            periods: [
              {
                id: 13,
                persons_x100: 200,
                start_at: tripStart - 10 * 86400,
                end_at: tripStart - 8 * 86400,
              },
            ],
          },
        ],
        expenses: [
          {
            id: 21,
            trip_id: 2,
            payer_member_id: 11,
            created_by_user_id: 101,
            amount_kopecks: 3_500_000,
            description: "квартира",
            spent_at: tripStart - 8 * 86400 - 3600,
            split_mode: "by_family_auto",
            version: 1,
            shares: [],
            has_receipt_photo: false,
            needs_review: true,
          },
          {
            id: 22,
            trip_id: 2,
            payer_member_id: 12,
            created_by_user_id: 103,
            amount_kopecks: 2_450_000,
            description: "отель",
            spent_at: tripStart - 9 * 86400,
            split_mode: "by_family_auto",
            version: 1,
            shares: [],
            has_receipt_photo: false,
            needs_review: false,
          },
          {
            id: 23,
            trip_id: 2,
            payer_member_id: 11,
            created_by_user_id: 101,
            amount_kopecks: 640_000,
            description: "домик и мангал",
            spent_at: tripStart - 9 * 86400 - 7200,
            split_mode: "by_family_auto",
            version: 1,
            shares: [],
            has_receipt_photo: false,
            needs_review: false,
          },
        ],
      },
    ],
  ]);

  let activeTripId: number | null = emptyActive ? null : 1;
  if (emptyActive) {
    trips.delete(1);
  }

  window.Telegram = {
    WebApp: {
      initData: "dev_preview=1",
      initDataUnsafe: { start_param: "g_1" },
      ready() {},
      expand() {},
      isVersionAtLeast() {
        return true;
      },
    },
  };

  const realFetch = window.fetch.bind(window);

  window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const rawUrl = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
    const url = new URL(rawUrl, window.location.origin);

    if (!url.pathname.startsWith("/api/")) {
      return realFetch(input, init);
    }

    const method = (init?.method ?? "GET").toUpperCase();
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;

    if (url.pathname === "/api/me/groups" && method === "GET") {
      const activeTrip = activeTripId !== null ? trips.get(activeTripId) : undefined;
      const payload: MyGroupsResponse = {
        user_id: viewerUserId,
        display_name: "Артём",
        groups: [
          {
            id: 1,
            title: "Тестовая группа",
            default_timezone: TZ,
            is_admin: isAdmin,
            active_trip_id: activeTripId,
            active_trip_name: activeTrip?.summary.name ?? null,
            trips_count: trips.size,
          },
          {
            id: 2,
            title: "Холдоми 2025",
            default_timezone: TZ,
            is_admin: false,
            active_trip_id: null,
            active_trip_name: null,
            trips_count: 1,
          },
        ],
      };
      return jsonResponse(payload);
    }

    if (url.pathname === "/api/groups/2/bootstrap" && method === "GET") {
      const archived = trips.get(2);
      const payload: BootstrapResponse = {
        group: { id: 2, title: "Холдоми 2025", default_timezone: TZ },
        viewer: { user_id: viewerUserId, display_name: "Артём", is_admin: false },
        active_trip_id: null,
        initial_expense_id: null,
        trips: archived ? [archived.summary] : [],
      };
      return jsonResponse(payload);
    }

    if (url.pathname === "/api/groups/1/bootstrap" && method === "GET") {
      const payload: BootstrapResponse = {
        group: { id: 1, title: "Тестовая группа", default_timezone: TZ },
        viewer: { user_id: viewerUserId, display_name: "Артём", is_admin: isAdmin },
        active_trip_id: activeTripId,
        initial_expense_id: null,
        trips: Array.from(trips.values()).map((t) => t.summary),
      };
      return jsonResponse(payload);
    }

    if (url.pathname === "/api/groups/1/trips" && method === "POST") {
      const req = body as CreateTripRequest;
      const now = Math.floor(Date.now() / 1000);
      const id = nextTripId++;
      const created: StoredTrip = {
        summary: {
          id,
          name: req.name,
          status: "active",
          timezone: req.timezone || TZ,
          start_at: now,
          end_at: null,
          inactivity_reminder_days: 5,
        },
        members: [
          {
            id: id * 100 + 1,
            user_id: viewerUserId,
            display_name: "Артём",
            periods_version: 1,
            periods: [{ id: nextPeriodId++, persons_x100: 200, start_at: now, end_at: null }],
          },
        ],
        expenses: [],
      };
      trips.set(id, created);
      activeTripId = id;
      return jsonResponse(computeTripDetail(created, viewerUserId, isAdmin));
    }

    const tripMatch = /^\/api\/groups\/(?:1|2)\/trips\/(\d+)(.*)$/.exec(url.pathname);
    if (!tripMatch) {
      return jsonResponse({ detail: "Маршрут не найден." }, 404);
    }

    const tripId = Number(tripMatch[1]);
    const rest = tripMatch[2];
    const trip = trips.get(tripId);
    if (!trip) {
      return jsonResponse({ detail: "Поездка не найдена." }, 404);
    }

    if (rest === "" && method === "GET") {
      return jsonResponse(computeTripDetail(trip, viewerUserId, isAdmin));
    }

    if (rest === "" && method === "PATCH") {
      const req = body as UpdateTripRequest;
      if (req.name) trip.summary.name = req.name;
      if (req.timezone) trip.summary.timezone = req.timezone;
      if (typeof req.inactivity_reminder_days === "number") {
        trip.summary.inactivity_reminder_days = req.inactivity_reminder_days;
      }
      return jsonResponse(computeTripDetail(trip, viewerUserId, isAdmin));
    }

    if (rest === "/close" && method === "POST") {
      const force = url.searchParams.get("force") === "true";
      const reviewCount = trip.expenses.filter((e) => e.needs_review).length;
      if (!force && reviewCount > 0) {
        return jsonResponse(
          {
            detail: `В поездке есть траты с пометкой «Уточнить» (${reviewCount}). Разберите их или подтвердите принудительное закрытие.`,
          },
          409,
        );
      }
      trip.summary.status = "closed";
      trip.summary.end_at = Math.floor(Date.now() / 1000);
      if (activeTripId === tripId) activeTripId = null;
      return jsonResponse(computeTripDetail(trip, viewerUserId, isAdmin));
    }

    if (rest === "/reopen" && method === "POST") {
      if (trip.summary.status !== "closed") {
        return jsonResponse({ detail: "Поездка уже активна." }, 409);
      }
      if (activeTripId !== null) {
        const active = trips.get(activeTripId);
        return jsonResponse(
          {
            detail: `Сперва завершите активную поездку «${active?.summary.name ?? ""}».`,
          },
          409,
        );
      }
      trip.summary.status = "active";
      trip.summary.end_at = null;
      activeTripId = tripId;
      return jsonResponse(computeTripDetail(trip, viewerUserId, isAdmin));
    }

    if (rest === "/leave" && method === "POST") {
      const now = Math.floor(Date.now() / 1000);
      const member = trip.members.find((m) => m.user_id === viewerUserId);
      if (member) {
        for (const p of member.periods) {
          if (p.end_at === null) p.end_at = now;
        }
        member.periods_version += 1;
      }
      return jsonResponse(computeTripDetail(trip, viewerUserId, isAdmin));
    }

    if (rest === "/join" && method === "POST") {
      const req = body as JoinTripRequest;
      const now = Math.floor(Date.now() / 1000);
      const startAt = req.start_mode === "trip_start" ? trip.summary.start_at : now;
      let member = trip.members.find((m) => m.user_id === viewerUserId);
      if (!member) {
        member = {
          id: Date.now(),
          user_id: viewerUserId,
          display_name: req.display_name || "Артём",
          periods_version: 1,
          periods: [],
        };
        trip.members.push(member);
      }
      member.periods.push({
        id: nextPeriodId++,
        persons_x100: req.persons_x100,
        start_at: startAt,
        end_at: null,
      });
      member.periods_version += 1;
      return jsonResponse(computeTripDetail(trip, viewerUserId, isAdmin));
    }

    const memberMatch = /^\/members\/(\d+)$/.exec(rest);
    if (memberMatch && method === "PATCH") {
      const memberId = Number(memberMatch[1]);
      const req = body as UpdateMemberRequest;
      const member = trip.members.find((m) => m.id === memberId);
      if (!member) return jsonResponse({ detail: "Участник не найден." }, 404);
      if (req.display_name) member.display_name = req.display_name;
      if (req.periods) {
        member.periods = req.periods.map((p) => ({
          id: nextPeriodId++,
          persons_x100: p.persons_x100,
          start_at: p.start_at,
          end_at: p.end_at ?? null,
        }));
        member.periods_version += 1;
      }
      return jsonResponse(computeTripDetail(trip, viewerUserId, isAdmin));
    }

    if (rest === "/expenses" && method === "POST") {
      const req = body as CreateExpenseRequest;
      trip.expenses.unshift({
        id: nextExpenseId++,
        trip_id: tripId,
        payer_member_id: req.payer_member_id,
        created_by_user_id: viewerUserId,
        amount_kopecks: req.amount_kopecks,
        description: req.description,
        spent_at: req.spent_at ?? Math.floor(Date.now() / 1000),
        split_mode: req.split_mode ?? "by_family_auto",
        version: 1,
        shares: (req.shares ?? []).map((s) => ({
          member_id: s.member_id,
          weight_x100: s.weight_x100 ?? null,
          amount_kopecks: s.amount_kopecks ?? null,
        })),
        has_receipt_photo: false,
        needs_review: Boolean(req.needs_review),
      });
      return jsonResponse(computeTripDetail(trip, viewerUserId, isAdmin));
    }

    const expenseMatch = /^\/expenses\/(\d+)(\/receipt)?$/.exec(rest);
    if (expenseMatch) {
      const expId = Number(expenseMatch[1]);
      const isReceipt = expenseMatch[2] === "/receipt";

      if (isReceipt && method === "GET") {
        return jsonResponse({ detail: "В dev-preview фото чека отключено." }, 404);
      }

      const idx = trip.expenses.findIndex((e) => e.id === expId);
      if (idx === -1) return jsonResponse({ detail: "Трата не найдена." }, 404);

      if (method === "PATCH") {
        const req = body as UpdateExpenseRequest;
        const current = trip.expenses[idx];
        trip.expenses[idx] = {
          ...current,
          payer_member_id: req.payer_member_id,
          amount_kopecks: req.amount_kopecks,
          description: req.description,
          spent_at: req.spent_at,
          split_mode: req.split_mode,
          shares: (req.shares ?? []).map((s) => ({
            member_id: s.member_id,
            weight_x100: s.weight_x100 ?? null,
            amount_kopecks: s.amount_kopecks ?? null,
          })),
          needs_review:
            typeof req.needs_review === "boolean"
              ? req.needs_review
              : current.needs_review,
          version: current.version + 1,
        };
        return jsonResponse(computeTripDetail(trip, viewerUserId, isAdmin));
      }

      if (method === "DELETE") {
        trip.expenses.splice(idx, 1);
        return jsonResponse(computeTripDetail(trip, viewerUserId, isAdmin));
      }
    }

    return jsonResponse({ detail: "Не поддерживается в dev-preview." }, 404);
  };

  return true;
}

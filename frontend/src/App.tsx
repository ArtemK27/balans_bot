import { useCallback, useEffect, useRef, useState } from "preact/hooks";

import {
  ApiError,
  createTrip,
  deleteExpense,
  getBootstrap,
  getMyGroups,
  getTripDetail,
  joinTrip,
  reopenTrip,
} from "./api";

import {
  getStartParam,
  hapticImpact,
  isInsideTelegram,
  parseStartParam,
  setBackButton,
  setClosingConfirmation,
} from "./telegram";

import type {
  AccessibleGroupDTO,
  BootstrapResponse,
  ExpenseDTO,
  TripDetailResponse,
} from "./types";

import { BottomSheet } from "./components/BottomSheet";
import { CreateTripSheet } from "./components/CreateTripSheet";
import { JoinTripSheet } from "./components/JoinTripSheet";
import { ArchiveScreen } from "./screens/ArchiveScreen";
import { ExpenseFormScreen } from "./screens/ExpenseFormScreen";
import { ExpensesScreen } from "./screens/ExpensesScreen";
import { OverviewScreen } from "./screens/OverviewScreen";
import { TripScreen } from "./screens/TripScreen";

const tabs = [
  ["overview", "Обзор"],
  ["expenses", "Траты"],
  ["trip", "Поездка"],
  ["archive", "Архив"],
] as const;

type Tab = (typeof tabs)[number][0];

function NavIcon({ id, active }: { id: Tab; active: boolean }) {
  const cls = active ? "nav-icon is-filled" : "nav-icon";

  switch (id) {
    case "overview":
      return active ? (
        <svg
          key="filled"
          class={cls}
          width="22"
          height="22"
          viewBox="0 0 24 24"
          fill="currentColor"
          aria-hidden="true"
        >
          <path d="M11.36 2.38a1 1 0 0 1 1.28 0l8.5 7.08A1 1 0 0 1 21.5 10.2V20a1.5 1.5 0 0 1-1.5 1.5h-5a1 1 0 0 1-1-1v-5.5h-4v5.5a1 1 0 0 1-1 1H4A1.5 1.5 0 0 1 2.5 20v-9.8a1 1 0 0 1 .36-.74l8.5-7.08Z" />
        </svg>
      ) : (
        <svg
          key="outline"
          class={cls}
          width="22"
          height="22"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="1.8"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5.5v-6.5h-5V21H4a1 1 0 0 1-1-1v-9.5Z" />
        </svg>
      );

    case "expenses":
      return active ? (
        <svg
          key="filled"
          class={cls}
          width="22"
          height="22"
          viewBox="0 0 24 24"
          fill="currentColor"
          aria-hidden="true"
        >
          <path
            fill-rule="evenodd"
            clip-rule="evenodd"
            d="M5 2.5A1 1 0 0 0 4 3.5V21a.8.8 0 0 0 1.2.7L8.5 19.8l3.1 1.8a.8.8 0 0 0 .8 0l3.1-1.8 3.3 1.9A.8.8 0 0 0 20 21V3.5a1 1 0 0 0-1-1H5Zm3.2 6a.9.9 0 0 1 .9-.9h5.8a.9.9 0 1 1 0 1.8H9.1a.9.9 0 0 1-.9-.9Zm0 4.2a.9.9 0 0 1 .9-.9h3.6a.9.9 0 1 1 0 1.8H9.1a.9.9 0 0 1-.9-.9Z"
          />
        </svg>
      ) : (
        <svg
          key="outline"
          class={cls}
          width="22"
          height="22"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="1.8"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <path d="M5 3h14v18l-3.5-2-3.5 2-3.5-2L5 21V3Z" />
          <path d="M9 8.5h6M9 12.5h4" />
        </svg>
      );

    case "trip":
      return active ? (
        <svg
          key="filled"
          class={cls}
          width="22"
          height="22"
          viewBox="0 0 24 24"
          fill="currentColor"
          aria-hidden="true"
        >
          <path
            d="M8.5 7V5a2.5 2.5 0 0 1 2.5-2.5h2A2.5 2.5 0 0 1 15.5 5v2"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
          />
          <path d="M5 6.5h14A2.5 2.5 0 0 1 21.5 9v2.2h-7.8v-.3a.8.8 0 0 0-.8-.8h-1.8a.8.8 0 0 0-.8.8v.3H2.5V9A2.5 2.5 0 0 1 5 6.5Z" />
          <path d="M2.5 12.6h7.8v.4a.8.8 0 0 0 .8.8h1.8a.8.8 0 0 0 .8-.8v-.4h7.8V18A2.5 2.5 0 0 1 19 20.5H5A2.5 2.5 0 0 1 2.5 18v-5.4Z" />
        </svg>
      ) : (
        <svg
          key="outline"
          class={cls}
          width="22"
          height="22"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="1.8"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <rect x="3" y="7" width="18" height="13" rx="2.5" />
          <path d="M9 7V5a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v2M3 12h18" />
        </svg>
      );

    case "archive":
      return active ? (
        <svg
          key="filled"
          class={cls}
          width="22"
          height="22"
          viewBox="0 0 24 24"
          fill="currentColor"
          aria-hidden="true"
        >
          <rect x="2.5" y="3.5" width="19" height="5" rx="1.5" />
          <path
            fill-rule="evenodd"
            clip-rule="evenodd"
            d="M4.5 10h15v8.5a2 2 0 0 1-2 2h-11a2 2 0 0 1-2-2V10Zm5.5 3a.9.9 0 0 0 0 1.8h4a.9.9 0 1 0 0-1.8h-4Z"
          />
        </svg>
      ) : (
        <svg
          key="outline"
          class={cls}
          width="22"
          height="22"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="1.8"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <rect x="3" y="4" width="18" height="5" rx="1.2" />
          <path d="M5 9v10a1.5 1.5 0 0 0 1.5 1.5h11A1.5 1.5 0 0 0 19 19V9M10 13.5h4" />
        </svg>
      );
  }
}

interface AppData {
  groupId: number;
  bootstrap: BootstrapResponse;
  detail: TripDetailResponse | null;
}

interface ExpenseFormState {
  editing: ExpenseDTO | null;
}

interface GroupAppProps {
  groupId: number;
  expenseId: number | null;
  accessibleGroups: AccessibleGroupDTO[] | null;
  onSelectGroup: (groupId: number) => void;
  onSyncGroupSummary: (
    groupId: number,
    activeTripId: number | null,
    activeTripName: string | null,
    tripsCount: number,
  ) => void;
}

interface GroupSwitcherModalProps {
  groups: AccessibleGroupDTO[];
  currentGroupId: number;
  onSelect: (groupId: number) => void;
  onClose: () => void;
}

function groupInitial(title: string): string {
  const trimmed = title.trim();
  if (!trimmed) {
    return "Г";
  }
  const first = Array.from(trimmed)[0] ?? "Г";
  return first.toLocaleUpperCase("ru");
}

function formatTripsCount(count: number): string {
  const mod100 = count % 100;
  const mod10 = count % 10;
  if (mod100 >= 11 && mod100 <= 14) {
    return `${count} поездок`;
  }
  if (mod10 === 1) {
    return `${count} поездка`;
  }
  if (mod10 >= 2 && mod10 <= 4) {
    return `${count} поездки`;
  }
  return `${count} поездок`;
}

function GroupSwitcherModal({
  groups,
  currentGroupId,
  onSelect,
  onClose,
}: GroupSwitcherModalProps) {
  return (
    <BottomSheet title="Мои группы" onClose={onClose}>
      <div class="group-option-list">
        {groups.map((group) => {
          const current = group.id === currentGroupId;
          const label = group.title || `Группа #${group.id}`;
          return (
            <button
              key={group.id}
              type="button"
              class={current ? "group-option is-current" : "group-option"}
              aria-current={current ? "true" : undefined}
              onClick={() => {
                hapticImpact("light");
                onClose();
                if (!current) {
                  onSelect(group.id);
                }
              }}
            >
              <span class="group-avatar group-avatar-lg" aria-hidden="true">
                {groupInitial(label)}
              </span>

              <span class="group-option-main">
                <span class="group-option-title">{label}</span>
                <span class="group-option-meta">
                  {group.active_trip_name ? (
                    <span class="badge badge-success badge-xs">
                      {group.active_trip_name}
                    </span>
                  ) : (
                    <span>
                      {group.trips_count > 0
                        ? `В архиве: ${formatTripsCount(group.trips_count)}`
                        : "Поездок пока нет"}
                    </span>
                  )}
                  {group.is_admin && (
                    <span class="badge badge-admin badge-xs">Админ</span>
                  )}
                </span>
              </span>

              {current && (
                <svg
                  class="group-option-check"
                  width="20"
                  height="20"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2.4"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  aria-hidden="true"
                >
                  <path d="M20 6 9 17l-5-5" />
                </svg>
              )}
            </button>
          );
        })}
      </div>
    </BottomSheet>
  );
}

function errorText(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "Не удалось получить ответ сервера.";
  }

  switch (error.status) {
    case 401:
      return "Сессия истекла. Откройте приложение заново из Telegram.";

    case 403:
      return "Нет доступа. Проверьте членство в группе и свои права.";

    case 503:
      return "Сервис временно недоступен. Попробуйте чуть позже.";

    case 0:
      return "Нет ответа от сервера. Проверьте подключение к интернету.";

    default:
      return error.detail;
  }
}

export function App() {
  const [start] = useState(() => parseStartParam(getStartParam()));
  const [selectedGroupId, setSelectedGroupId] = useState<number | null>(
    start?.groupId ?? null,
  );
  const [selectedExpenseId, setSelectedExpenseId] = useState<number | null>(
    start?.expenseId ?? null,
  );

  const [accessibleGroups, setAccessibleGroups] = useState<
    AccessibleGroupDTO[] | null
  >(null);
  const [groupsLoading, setGroupsLoading] = useState(false);
  const [groupsError, setGroupsError] = useState("");
  const [groupsAttempt, setGroupsAttempt] = useState(0);

  const insideTelegram = isInsideTelegram();

  useEffect(() => {
    if (!insideTelegram) {
      return;
    }

    const controller = new AbortController();
    setGroupsLoading(true);
    setGroupsError("");

    void getMyGroups(controller.signal)
      .then((res) => {
        if (controller.signal.aborted) {
          return;
        }
        setAccessibleGroups(res.groups);
        setGroupsLoading(false);
      })
      .catch((cause: unknown) => {
        if (controller.signal.aborted) {
          return;
        }
        setGroupsError(errorText(cause));
        setGroupsLoading(false);
      });

    return () => {
      controller.abort();
    };
  }, [insideTelegram, groupsAttempt]);

  useEffect(() => {
    if (
      selectedGroupId === null &&
      accessibleGroups !== null &&
      accessibleGroups.length === 1
    ) {
      setSelectedGroupId(accessibleGroups[0].id);
      setSelectedExpenseId(null);
    }
  }, [selectedGroupId, accessibleGroups]);

  const handleSelectGroup = useCallback((nextGroupId: number): void => {
    setSelectedGroupId(nextGroupId);
    setSelectedExpenseId(null);
    window.scrollTo(0, 0);
  }, []);

  const handleSyncGroupSummary = useCallback(
    (
      groupId: number,
      activeTripId: number | null,
      activeTripName: string | null,
      tripsCount: number,
    ): void => {
      setAccessibleGroups((prev) => {
        if (!prev) {
          return prev;
        }
        return prev.map((g) =>
          g.id === groupId
            ? {
                ...g,
                active_trip_id: activeTripId,
                active_trip_name: activeTripName,
                trips_count: tripsCount,
              }
            : g,
        );
      });
    },
    [],
  );

  if (!insideTelegram) {
    return (
      <main class="app-shell no-nav">
        <div class="screen fullscreen-state">
          <section class="card stack text-center">
            <svg
              width="56"
              height="56"
              viewBox="0 0 24 24"
              fill="none"
              stroke="var(--accent)"
              stroke-width="1.6"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
              style={{ marginInline: "auto" }}
            >
              <path d="M21 3 3 10l7 3 3 7 8-17Z" />
              <path d="m10 13 5-5" />
            </svg>

            <h1 class="page-title">Баланс поездки</h1>

            <p>
              Откройте Mini App через Telegram (кнопка /status или /app в группе
              или в личке бота).
            </p>
          </section>
        </div>
      </main>
    );
  }

  if (selectedGroupId === null) {
    return (
      <main class="app-shell no-nav">
        <div class="screen">
          <header class="screen-header">
            <div>
              <h1 class="page-title">Мои группы</h1>
              <p class="page-subtitle">Выберите группу для просмотра поездок</p>
            </div>
          </header>

          {groupsLoading || (accessibleGroups === null && !groupsError) ? (
            <section class="card loading-state" role="status">
              <span class="spinner" aria-hidden="true" />
              <p>Загружаем ваши группы…</p>
            </section>
          ) : groupsError ? (
            <section class="card stack" role="alert">
              <h2 class="card-title">Не удалось загрузить список групп</h2>
              <p>{groupsError}</p>
              <button
                type="button"
                class="btn btn-primary btn-block"
                onClick={() => {
                  hapticImpact("light");
                  setGroupsAttempt((v) => v + 1);
                }}
              >
                Повторить
              </button>
            </section>
          ) : accessibleGroups && accessibleGroups.length === 0 ? (
            <section class="card stack text-center">
              <h2 class="card-title">Группы пока не найдены</h2>
              <p class="hint">
                Добавьте бота в Telegram-группу с друзьями и запустите там
                команду /start или /app.
              </p>
              <button
                type="button"
                class="btn btn-secondary btn-block"
                onClick={() => {
                  hapticImpact("light");
                  setGroupsAttempt((v) => v + 1);
                }}
              >
                Обновить список
              </button>
            </section>
          ) : (
            <div class="group-option-list">
              {(accessibleGroups ?? []).map((group) => {
                const label = group.title || `Группа #${group.id}`;
                return (
                  <button
                    key={group.id}
                    type="button"
                    class="group-option"
                    onClick={() => {
                      hapticImpact("light");
                      handleSelectGroup(group.id);
                    }}
                  >
                    <span
                      class="group-avatar group-avatar-lg"
                      aria-hidden="true"
                    >
                      {groupInitial(label)}
                    </span>

                    <span class="group-option-main">
                      <span class="group-option-title">{label}</span>
                      <span class="group-option-meta">
                        {group.active_trip_name ? (
                          <span class="badge badge-success badge-xs">
                            {group.active_trip_name}
                          </span>
                        ) : (
                          <span>
                            {group.trips_count > 0
                              ? `В архиве: ${formatTripsCount(group.trips_count)}`
                              : "Поездок пока нет"}
                          </span>
                        )}
                        {group.is_admin && (
                          <span class="badge badge-admin badge-xs">Админ</span>
                        )}
                      </span>
                    </span>

                    <svg
                      width="18"
                      height="18"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="var(--hint)"
                      stroke-width="2"
                      stroke-linecap="round"
                      stroke-linejoin="round"
                      aria-hidden="true"
                    >
                      <path d="m9 18 6-6-6-6" />
                    </svg>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </main>
    );
  }

  return (
    <GroupApp
      groupId={selectedGroupId}
      expenseId={selectedExpenseId}
      accessibleGroups={accessibleGroups}
      onSelectGroup={handleSelectGroup}
      onSyncGroupSummary={handleSyncGroupSummary}
    />
  );
}

function TabSkeleton({ tab }: { tab: Tab }) {
  if (tab === "overview") {
    return (
      <div class="screen" role="status" aria-label="Загружаем поездки">
        <span class="sr-only">Загружаем поездки…</span>
        <section class="hero-card">
          <div class="hero-header">
            <div class="skeleton skeleton-title" />
            <div class="skeleton skeleton-badge" />
          </div>
          <div class="stack-sm">
            <div class="skeleton skeleton-label" />
            <div class="skeleton skeleton-amount" />
          </div>
          <div class="hero-stats stats-grid">
            <div class="stack-sm">
              <div class="skeleton skeleton-label" />
              <div class="skeleton skeleton-stat" />
            </div>
            <div class="stack-sm">
              <div class="skeleton skeleton-label" />
              <div class="skeleton skeleton-stat" />
            </div>
          </div>
          <div class="skeleton skeleton-btn" />
        </section>

        <section class="section">
          <div class="skeleton skeleton-section-title" />
          <div class="list skeleton-list">
            <div class="skeleton-list-row">
              <div class="skeleton skeleton-line-lg" />
              <div class="skeleton skeleton-line-sm" />
            </div>
            <div class="skeleton-list-row">
              <div class="skeleton skeleton-line-md" />
              <div class="skeleton skeleton-line-sm" />
            </div>
          </div>
        </section>
      </div>
    );
  }

  return (
    <div class="screen" role="status" aria-label="Загружаем данные">
      <span class="sr-only">Загружаем данные…</span>
      <div class="stack-sm">
        <div class="skeleton skeleton-title" />
        <div class="skeleton skeleton-label" />
      </div>
      <div class="list skeleton-list">
        <div class="skeleton-list-row">
          <div class="skeleton skeleton-line-lg" />
          <div class="skeleton skeleton-line-sm" />
        </div>
        <div class="skeleton-list-row">
          <div class="skeleton skeleton-line-md" />
          <div class="skeleton skeleton-line-sm" />
        </div>
        <div class="skeleton-list-row">
          <div class="skeleton skeleton-line-lg" />
          <div class="skeleton skeleton-line-sm" />
        </div>
      </div>
    </div>
  );
}

function GroupApp({
  groupId,
  expenseId,
  accessibleGroups,
  onSelectGroup,
  onSyncGroupSummary,
}: GroupAppProps) {
  const [data, setData] = useState<AppData | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);

  const [initialExpenseId, setInitialExpenseId] = useState(expenseId);
  const [reviewFilter, setReviewFilter] = useState(false);

  const [tab, setTab] = useState<Tab>(
    expenseId === null ? "overview" : "expenses",
  );
  const tabRef = useRef<Tab>(tab);
  tabRef.current = tab;

  const [form, setForm] = useState<ExpenseFormState | null>(null);
  const [formDirty, setFormDirty] = useState(false);
  const [formBusy, setFormBusy] = useState(false);
  const [groupSwitcherOpen, setGroupSwitcherOpen] = useState(false);
  const [joinSheetOpen, setJoinSheetOpen] = useState(false);
  const [createSheetOpen, setCreateSheetOpen] = useState(false);
  const [busy, setBusy] = useState(false);

  const mutationLock = useRef(false);
  const activeRead = useRef<AbortController | null>(null);

  const [toast, setToast] = useState<{ message: string } | null>(null);

  const notify = useCallback((message: string): void => {
    setToast({ message });
  }, []);

  const consumeInitialExpense = useCallback((): void => {
    setInitialExpenseId(null);
  }, []);

  useEffect(() => {
    if (!toast) {
      return;
    }

    const timer = window.setTimeout(() => {
      setToast(null);
    }, 4200);

    return () => window.clearTimeout(timer);
  }, [toast]);

  const closeForm = useCallback((): void => {
    activeRead.current?.abort();
    setFormDirty(false);
    setFormBusy(false);
    setForm(null);
  }, []);

  const load = useCallback(async (): Promise<void> => {
    activeRead.current?.abort();

    const controller = new AbortController();
    activeRead.current = controller;

    const { signal } = controller;

    setError("");

    try {
      const bootstrap = await getBootstrap(groupId, signal);
      const activeTripId = bootstrap.active_trip_id;

      const detail =
        activeTripId === null
          ? null
          : await getTripDetail(groupId, activeTripId, signal);

      if (signal.aborted) {
        return;
      }

      if (detail && detail.trip.status !== "active") {
        throw new ApiError(
          409,
          "Поездка уже закрыта. Обновите список поездок.",
        );
      }

      setData({ groupId, bootstrap, detail });

      if (!detail) {
        setInitialExpenseId(null);
        setReviewFilter(false);
        // Сохраняем «Архив» и «Обзор» при переключении групп; сбрасываем только вкладки активной поездки.
        if (tabRef.current === "expenses" || tabRef.current === "trip") {
          setTab("overview");
        }
      }
    } catch (cause: unknown) {
      if (!signal.aborted) {
        setError(errorText(cause));
      }
    }
  }, [groupId]);

  useEffect(() => {
    // При смене группы закрываем временные формы/шторки, но сохраняем текущую вкладку.
    setForm(null);
    setFormDirty(false);
    setFormBusy(false);
    setJoinSheetOpen(false);
    setCreateSheetOpen(false);
    setReviewFilter(false);
    setInitialExpenseId(expenseId);

    void load();

    return () => {
      activeRead.current?.abort();
    };
  }, [load, attempt, expenseId]);

  useEffect(() => {
    const overlayActive =
      form !== null || groupSwitcherOpen || joinSheetOpen || createSheetOpen;

    setBackButton(overlayActive, () => {
      if (groupSwitcherOpen) {
        setGroupSwitcherOpen(false);
        return;
      }

      if (joinSheetOpen && !busy) {
        setJoinSheetOpen(false);
        return;
      }

      if (createSheetOpen && !busy) {
        setCreateSheetOpen(false);
        return;
      }

      if (form !== null) {
        if (formBusy) {
          return;
        }

        if (
          !formDirty ||
          window.confirm("Выйти без сохранения изменений?")
        ) {
          closeForm();
        }
      }
    });

    return () => setBackButton(false);
  }, [
    form,
    formDirty,
    formBusy,
    closeForm,
    groupSwitcherOpen,
    joinSheetOpen,
    createSheetOpen,
    busy,
  ]);

  useEffect(() => {
    setClosingConfirmation(form !== null && formDirty);

    return () => setClosingConfirmation(false);
  }, [form, formDirty]);

  function applyTrip(
    updated: TripDetailResponse,
    message: string,
  ): void {
    activeRead.current?.abort();

    const { trip } = updated;
    const active = trip.status === "active";

    setData((previous) => {
      if (!previous || previous.groupId !== groupId) {
        return previous;
      }

      const otherTrips = previous.bootstrap.trips.filter(
        (item) => item.id !== trip.id,
      );
      const nextTrips = [trip, ...otherTrips];

      onSyncGroupSummary(
        groupId,
        active ? trip.id : null,
        active ? trip.name : null,
        nextTrips.length,
      );

      return {
        groupId,
        bootstrap: {
          ...previous.bootstrap,
          trips: nextTrips,
          active_trip_id: active ? trip.id : null,
        },
        detail: active ? updated : null,
      };
    });

    if (!active) {
      closeForm();
      setJoinSheetOpen(false);
      setInitialExpenseId(null);
      setReviewFilter(false);
      setTab("archive");
    }

    notify(message);
  }

  async function mutate(
    action: () => Promise<TripDetailResponse>,
    message: string,
    after?: () => void,
  ): Promise<void> {
    if (mutationLock.current) {
      return;
    }

    mutationLock.current = true;
    setBusy(true);

    try {
      const updated = await action();
      applyTrip(updated, message);
      after?.();
    } catch (cause: unknown) {
      const needsRefresh =
        cause instanceof ApiError &&
        [0, 404, 409, 502, 503, 504].includes(cause.status);

      if (needsRefresh) {
        notify(
          cause.status === 0
            ? "Ответ потерян. Проверьте результат после обновления."
            : errorText(cause),
        );

        // Повторяем только чтение. Запись могла завершиться на сервере.
        await load();
      } else {
        notify(errorText(cause));
      }
    } finally {
      mutationLock.current = false;
      setBusy(false);
    }
  }

  async function runSheetMutation(
    action: () => Promise<TripDetailResponse>,
    message: string,
    after?: () => void,
  ): Promise<void> {
    if (mutationLock.current) {
      return;
    }

    mutationLock.current = true;
    setBusy(true);

    try {
      const updated = await action();
      applyTrip(updated, message);
      after?.();
    } catch (cause: unknown) {
      const needsRefresh =
        cause instanceof ApiError &&
        [0, 404, 409, 502, 503, 504].includes(cause.status);

      if (needsRefresh) {
        await load();
      }
      throw cause;
    } finally {
      mutationLock.current = false;
      setBusy(false);
    }
  }

  const currentData = data && data.groupId === groupId ? data : null;
  const switchingGroup = currentData === null && !error;

  const hideBottomNav = form !== null;
  const shellClass = [
    "app-shell",
    hideBottomNav ? "no-nav" : "",
    form !== null ? "has-sticky-actions" : "",
  ]
    .filter(Boolean)
    .join(" ");

  const showGroupSwitcher =
    !hideBottomNav &&
    (tab === "overview" || tab === "archive" || Boolean(error)) &&
    accessibleGroups !== null &&
    accessibleGroups.length > 1;
  const currentGroupLabel =
    currentData?.bootstrap.group.title ||
    accessibleGroups?.find((g) => g.id === groupId)?.title ||
    `Группа #${groupId}`;

  const bootstrap = currentData?.bootstrap ?? null;
  const detail = currentData?.detail ?? null;

  const closedTrips = bootstrap
    ? bootstrap.trips
        .filter((trip) => trip.status === "closed")
        .sort(
          (a, b) =>
            (b.end_at ?? b.start_at) - (a.end_at ?? a.start_at) ||
            b.id - a.id,
        )
    : [];

  function openAddExpense(): void {
    if (mutationLock.current) {
      return;
    }

    if (!detail?.members.length) {
      notify("Сначала добавьте участников поездки.");
      return;
    }

    hapticImpact("medium");
    setFormDirty(false);
    setForm({ editing: null });
    window.scrollTo(0, 0);
  }

  function openEditExpense(expense: ExpenseDTO): void {
    if (
      mutationLock.current ||
      !expense.can_edit ||
      expense.trip_id !== detail?.trip.id
    ) {
      return;
    }

    setFormDirty(false);
    setForm({ editing: expense });
    window.scrollTo(0, 0);
  }

  async function reloadTrip(): Promise<void> {
    if (!detail) {
      return;
    }

    activeRead.current?.abort();

    const controller = new AbortController();
    activeRead.current = controller;

    try {
      const updated = await getTripDetail(
        groupId,
        detail.trip.id,
        controller.signal,
      );

      if (controller.signal.aborted) {
        return;
      }

      applyTrip(
        updated,
        updated.trip.status === "closed"
          ? "Поездка закрыта"
          : "Данные обновлены",
      );

      if (form?.editing) {
        const editing = updated.expenses.find(
          (expense) => expense.id === form.editing?.id,
        );

        if (editing?.can_edit && updated.trip.status === "active") {
          setFormDirty(false);
          setForm({ editing });
        } else {
          closeForm();

          if (updated.trip.status === "active") {
            notify("Трата удалена или больше недоступна для изменения.");
          }
        }
      }
    } catch (cause: unknown) {
      if (!controller.signal.aborted) {
        notify(errorText(cause));
      }
    }
  }

  function openReviewExpenses(): void {
    if (mutationLock.current || !detail) {
      return;
    }

    hapticImpact("light");
    setInitialExpenseId(null);
    setReviewFilter(true);
    setTab("expenses");
    window.scrollTo(0, 0);
  }

  function navigate(next: Tab): void {
    if (mutationLock.current || switchingGroup) {
      return;
    }

    if (next !== tab) {
      hapticImpact("light");
    }

    setTab(next);
    window.scrollTo(0, 0);
  }

  const viewerMember = detail
    ? detail.members.find((m) => m.id === detail.viewer_member_id)
    : undefined;

  return (
    <div class={shellClass}>
      {showGroupSwitcher && (
        <div class="group-bar">
          <button
            type="button"
            class="group-switcher-btn"
            aria-label="Переключить группу"
            disabled={busy}
            onClick={() => {
              hapticImpact("light");
              setGroupSwitcherOpen(true);
            }}
          >
            <span class="group-switcher-left">
              <span class="group-avatar" aria-hidden="true">
                {groupInitial(currentGroupLabel)}
              </span>
              <span class="group-switcher-name">{currentGroupLabel}</span>
            </span>

            <span class="group-switcher-right" aria-hidden="true">
              <svg
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
              >
                <path d="m7 15 5 5 5-5" />
                <path d="m7 9 5-5 5 5" />
              </svg>
            </span>
          </button>
        </div>
      )}

      {error ? (
        <div class="screen fullscreen-state">
          <section class="card stack" role="alert">
            <h1 class="page-title">Не удалось загрузить данные</h1>

            <p>{error}</p>

            <button
              type="button"
              class="btn btn-primary btn-block"
              onClick={() => {
                hapticImpact("light");
                setError("");
                setAttempt((value) => value + 1);
              }}
            >
              Повторить
            </button>

            {accessibleGroups && accessibleGroups.length > 1 && (
              <button
                type="button"
                class="btn btn-secondary btn-block"
                onClick={() => {
                  hapticImpact("light");
                  setGroupSwitcherOpen(true);
                }}
              >
                Выбрать другую группу
              </button>
            )}
          </section>
        </div>
      ) : switchingGroup || !bootstrap ? (
        <TabSkeleton tab={tab} />
      ) : form && detail ? (
        <ExpenseFormScreen
          key={form.editing?.version ?? "create"}
          groupId={groupId}
          viewerUserId={bootstrap.viewer.user_id}
          tripDetail={detail}
          editingExpense={form.editing}
          onSaved={(updated, message) => {
            closeForm();
            applyTrip(updated, message);
          }}
          onReloadTrip={reloadTrip}
          onCancel={closeForm}
          onDirtyChange={setFormDirty}
          onBusyChange={setFormBusy}
          onToast={notify}
        />
      ) : tab === "trip" && detail ? (
        <TripScreen
          key={`${groupId}:${detail.trip.id}`}
          groupId={groupId}
          tripDetail={detail}
          isAdmin={bootstrap.viewer.is_admin}
          busy={busy}
          onTripUpdated={applyTrip}
          onTripClosed={(updated) => {
            applyTrip(updated, "Поездка закрыта");
          }}
          onReloadTrip={reloadTrip}
          onReviewExpenses={openReviewExpenses}
          onOpenJoin={() => setJoinSheetOpen(true)}
          onToast={notify}
        />
      ) : tab === "archive" ? (
        <ArchiveScreen
          key={groupId}
          groupId={groupId}
          closedTrips={closedTrips}
          isAdmin={bootstrap.viewer.is_admin}
          busy={busy}
          activeTripName={detail?.trip.name ?? null}
          onReopenTrip={(tripId) =>
            mutate(
              () => reopenTrip(groupId, tripId),
              "Поездка возвращена в активные",
              () => {
                setTab("overview");
                window.scrollTo(0, 0);
              },
            )
          }
          onToast={notify}
        />
      ) : tab === "expenses" && detail ? (
        <ExpensesScreen
          key={`${groupId}:${detail.trip.id}`}
          groupId={groupId}
          tripDetail={detail}
          initialExpenseId={initialExpenseId}
          onConsumeInitialExpense={consumeInitialExpense}
          reviewOnly={reviewFilter}
          onReviewOnlyChange={setReviewFilter}
          onAddExpense={openAddExpense}
          onEditExpense={openEditExpense}
          onDeleteExpense={(expense) =>
            mutate(
              () =>
                deleteExpense(
                  groupId,
                  detail.trip.id,
                  expense.id,
                  expense.version,
                ),
              "Трата удалена",
            )
          }
          onToast={notify}
        />
      ) : (
        <OverviewScreen
          key={`${groupId}:${detail?.trip.id ?? "empty"}`}
          bootstrap={bootstrap}
          tripDetail={detail}
          showGroupSwitcher={showGroupSwitcher}
          busy={busy}
          onOpenAddExpense={openAddExpense}
          onOpenJoin={() => setJoinSheetOpen(true)}
          onOpenCreateTrip={() => setCreateSheetOpen(true)}
          onOpenReviewExpenses={openReviewExpenses}
          onNavigateTab={navigate}
          onToast={notify}
        />
      )}

      {!hideBottomNav && (
        <nav class="bottom-nav" aria-label="Разделы">
          <div class="bottom-nav-inner">
            <span
              class="nav-indicator"
              aria-hidden="true"
              style={{
                transform: `translateX(${Math.max(0, tabs.findIndex(([id]) => id === tab)) * 100}%)`,
              }}
            />
            {tabs.map(([id, label]) => {
              const isActive = tab === id;
              return (
                <button
                  type="button"
                  key={id}
                  class={isActive ? "nav-item active" : "nav-item"}
                  aria-current={isActive ? "page" : undefined}
                  disabled={
                    busy ||
                    switchingGroup ||
                    ((id === "expenses" || id === "trip") && !detail)
                  }
                  onClick={() => navigate(id)}
                >
                  <NavIcon id={id} active={isActive} />
                  <span class="nav-label">{label}</span>
                </button>
              );
            })}
          </div>
        </nav>
      )}

      {groupSwitcherOpen && accessibleGroups && (
        <GroupSwitcherModal
          groups={accessibleGroups}
          currentGroupId={groupId}
          onSelect={onSelectGroup}
          onClose={() => setGroupSwitcherOpen(false)}
        />
      )}

      {joinSheetOpen && detail && (
        <JoinTripSheet
          tripName={detail.trip.name}
          hasExpenses={detail.expenses.length > 0}
          hasPriorPeriods={(viewerMember?.periods.length ?? 0) > 0}
          defaultDisplayName={viewerMember?.display_name}
          busy={busy}
          onSubmit={(request) =>
            runSheetMutation(
              () => joinTrip(groupId, detail.trip.id, request),
              "Вы присоединились к поездке",
            )
          }
          onClose={() => setJoinSheetOpen(false)}
        />
      )}

      {createSheetOpen && bootstrap && !detail && (
        <CreateTripSheet
          defaultTimezone={bootstrap.group.default_timezone}
          closedTrips={closedTrips}
          busy={busy}
          onSubmit={(request) =>
            runSheetMutation(
              () => createTrip(groupId, request),
              "Поездка создана",
              () => {
                setTab("overview");
                window.scrollTo(0, 0);
              },
            )
          }
          onClose={() => setCreateSheetOpen(false)}
        />
      )}

      {toast && (
        <div class="toast" role="status" aria-live="polite">
          <span>{toast.message}</span>

          <button
            type="button"
            aria-label="Скрыть сообщение"
            onClick={() => setToast(null)}
          >
            ×
          </button>
        </div>
      )}
    </div>
  );
}

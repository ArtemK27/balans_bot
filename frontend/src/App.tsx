import { useCallback, useEffect, useRef, useState } from "preact/hooks";

import {
  ApiError,
  createTrip,
  deleteExpense,
  getBootstrap,
  getTripDetail,
  joinTrip,
  reopenTrip,
} from "./api";

import {
  getStartParam,
  hapticImpact,
  hapticSelection,
  isInsideTelegram,
  parseStartParam,
  setBackButton,
  setClosingConfirmation,
} from "./telegram";

import type {
  BootstrapResponse,
  ExpenseDTO,
  TripDetailResponse,
} from "./types";

import { OverviewScreen } from "./screens/OverviewScreen";
import { ExpensesScreen } from "./screens/ExpensesScreen";
import { ExpenseFormScreen } from "./screens/ExpenseFormScreen";
import { MembersScreen } from "./screens/MembersScreen";
import { ArchiveScreen } from "./screens/ArchiveScreen";
import { TripSettingsScreen } from "./screens/TripSettingsScreen";

const tabs = [
  [
    "overview",
    "Обзор",
    "M3 10 12 3l9 7v11h-7v-7h-4v7H3Z",
  ],
  [
    "expenses",
    "Траты",
    "M5 3h14v18l-3.5-2-3.5 2-3.5-2L5 21ZM9 8h6M9 12h4",
  ],
  [
    "members",
    "Участники",
    "M11 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM1 21v-2a6 5 0 0 1 12 0v2M15 5a4 4 0 0 1 0 7m2 3q5 0 5 6",
  ],
  [
    "archive",
    "Архив",
    "M3 4h18v5H3ZM5 9v11h14V9M10 13h4",
  ],
] as const;

type Tab = (typeof tabs)[number][0];

interface AppData {
  bootstrap: BootstrapResponse;
  detail: TripDetailResponse | null;
}

interface ExpenseFormState {
  editing: ExpenseDTO | null;
}

interface GroupAppProps {
  groupId: number;
  expenseId: number | null;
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

  if (!isInsideTelegram() || !start?.groupId) {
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
              Откройте Mini App через кнопку в Telegram-группе
              (/status или /app).
            </p>

            <p class="hint">
              Так приложение определит вашу группу и загрузит её поездки.
            </p>
          </section>
        </div>
      </main>
    );
  }

  return (
    <GroupApp
      groupId={start.groupId}
      expenseId={start.expenseId}
    />
  );
}

function GroupApp({ groupId, expenseId }: GroupAppProps) {
  const [data, setData] = useState<AppData | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);

  const [initialExpenseId, setInitialExpenseId] = useState(expenseId);
  const [reviewFilter, setReviewFilter] = useState(false);

  const [tab, setTab] = useState<Tab>(
    expenseId === null ? "overview" : "expenses",
  );

  const [form, setForm] = useState<ExpenseFormState | null>(null);
  const [formDirty, setFormDirty] = useState(false);
  const [formBusy, setFormBusy] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsBusy, setSettingsBusy] = useState(false);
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

      setData({ bootstrap, detail });

      if (!detail) {
        setInitialExpenseId(null);
        setReviewFilter(false);
        setTab("overview");
      }
    } catch (cause: unknown) {
      if (!signal.aborted) {
        setError(errorText(cause));
      }
    }
  }, [groupId]);

  useEffect(() => {
    void load();

    return () => {
      activeRead.current?.abort();
    };
  }, [load, attempt]);

  const closeForm = useCallback((): void => {
    activeRead.current?.abort();
    setFormDirty(false);
    setFormBusy(false);
    setForm(null);
  }, []);

  const closeSettings = useCallback((): void => {
    setSettingsBusy(false);
    setSettingsOpen(false);
  }, []);

  useEffect(() => {
    const overlayActive = form !== null || settingsOpen;

    setBackButton(overlayActive, () => {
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
        return;
      }

      if (settingsOpen && !settingsBusy) {
        closeSettings();
      }
    });

    return () => setBackButton(false);
  }, [form, formDirty, formBusy, closeForm, settingsOpen, settingsBusy, closeSettings]);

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
      if (!previous) {
        return previous;
      }

      const otherTrips = previous.bootstrap.trips.filter(
        (item) => item.id !== trip.id,
      );

      return {
        bootstrap: {
          ...previous.bootstrap,
          trips: [trip, ...otherTrips],
          active_trip_id: active ? trip.id : null,
        },
        detail: active ? updated : null,
      };
    });

    if (!active) {
      closeForm();
      closeSettings();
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

  if (error) {
    return (
      <main class="app-shell no-nav">
        <div class="screen fullscreen-state">
          <section class="card stack" role="alert">
            <h1 class="page-title">
              Не удалось загрузить данные
            </h1>

            <p>{error}</p>

            <button
              type="button"
              class="btn btn-primary btn-block"
              onClick={() => {
                hapticImpact("light");
                setError("");
                setData(null);
                setAttempt((value) => value + 1);
              }}
            >
              Повторить
            </button>
          </section>
        </div>
      </main>
    );
  }

  if (!data) {
    return (
      <main class="app-shell no-nav">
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

          <section class="section">
            <div class="skeleton skeleton-section-title" />
            <div class="list skeleton-list">
              <div class="skeleton-list-row">
                <div class="skeleton skeleton-line-md" />
                <div class="skeleton skeleton-line-sm" />
              </div>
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
      </main>
    );
  }

  const { bootstrap, detail } = data;

  const closedTrips = bootstrap.trips
    .filter((trip) => trip.status === "closed")
    .sort(
      (a, b) =>
        (b.end_at ?? b.start_at) - (a.end_at ?? a.start_at) ||
        b.id - a.id,
    );

  function openAddExpense(): void {
    if (mutationLock.current) {
      return;
    }

    if (!detail?.members.length) {
      notify("Сначала добавьте участников поездки.");
      return;
    }

    hapticImpact("light");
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

  function openSettings(): void {
    if (mutationLock.current || !detail) {
      return;
    }

    hapticImpact("light");
    setSettingsOpen(true);
    window.scrollTo(0, 0);
  }

  function openReviewExpenses(): void {
    if (mutationLock.current || !detail) {
      return;
    }

    hapticImpact("light");
    setSettingsOpen(false);
    setInitialExpenseId(null);
    setReviewFilter(true);
    setTab("expenses");
    window.scrollTo(0, 0);
  }

  function navigate(next: Tab): void {
    if (mutationLock.current) {
      return;
    }

    if (next !== tab) {
      hapticSelection();
    }

    setSettingsOpen(false);
    setTab(next);
    window.scrollTo(0, 0);
  }

  const hideBottomNav = form !== null || (settingsOpen && detail !== null);
  const shellClass = [
    "app-shell",
    hideBottomNav ? "no-nav" : "",
    form !== null ? "has-sticky-actions" : "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <div class={shellClass}>
      {form && detail ? (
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
      ) : settingsOpen && detail ? (
        <TripSettingsScreen
          key={detail.trip.id}
          groupId={groupId}
          tripDetail={detail}
          isAdmin={bootstrap.viewer.is_admin}
          onTripUpdated={applyTrip}
          onTripClosed={(updated) => {
            applyTrip(updated, "Поездка закрыта");
          }}
          onReloadTrip={reloadTrip}
          onReviewExpenses={openReviewExpenses}
          onClose={closeSettings}
          onBusyChange={setSettingsBusy}
          onToast={notify}
        />
      ) : tab === "members" ? (
        <MembersScreen
          bootstrap={bootstrap}
          tripDetail={detail}
          onTripUpdated={applyTrip}
          onTripCreated={(updated) => {
            applyTrip(updated, "Поездка создана");
            navigate("overview");
          }}
          onReloadTrip={reloadTrip}
          onToast={notify}
        />
      ) : tab === "archive" ? (
        <ArchiveScreen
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
          key={detail.trip.id}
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
          key={detail?.trip.id ?? "empty"}
          bootstrap={bootstrap}
          tripDetail={detail}
          busy={busy}
          onOpenAddExpense={openAddExpense}
          onOpenSettings={openSettings}
          onOpenReviewExpenses={openReviewExpenses}
          onNavigateTab={navigate}
          onToast={notify}
          onJoinTrip={(request) =>
            detail
              ? mutate(
                  () => joinTrip(groupId, detail.trip.id, request),
                  "Вы присоединились к поездке",
                )
              : Promise.resolve()
          }
          onCreateTrip={(request) =>
            mutate(
              () => createTrip(groupId, request),
              "Поездка создана",
            )
          }
        />
      )}

      {!hideBottomNav && (
        <nav class="bottom-nav" aria-label="Разделы">
          <div class="bottom-nav-inner">
            {tabs.map(([id, label, path]) => (
              <button
                type="button"
                key={id}
                class={tab === id ? "nav-item active" : "nav-item"}
                aria-current={tab === id ? "page" : undefined}
                disabled={busy || (id === "expenses" && !detail)}
                onClick={() => navigate(id)}
              >
                <svg
                  class="nav-icon"
                  width="24"
                  height="24"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="1.8"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  aria-hidden="true"
                >
                  <path d={path} />
                </svg>

                <span class="nav-label">{label}</span>
              </button>
            ))}
          </div>
        </nav>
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

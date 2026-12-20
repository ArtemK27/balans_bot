import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";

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
  const dialog = useRef<HTMLDialogElement>(null);

  useLayoutEffect(() => {
    const node = dialog.current;
    if (!node) {
      return;
    }

    const previous = document.activeElement;
    document.body.classList.add("modal-open");

    if (node.showModal) {
      node.showModal();
    } else {
      node.setAttribute("open", "");
    }

    return () => {
      node.close?.();
      document.body.classList.remove("modal-open");

      if (previous instanceof HTMLElement && previous.isConnected) {
        previous.focus({ preventScroll: true });
      }
    };
  }, []);

  return (
    <dialog
      ref={dialog}
      class="modal-backdrop"
      aria-labelledby="group-switcher-heading"
      aria-modal="true"
      style={{
        margin: 0,
        border: 0,
        width: "100%",
        height: "100%",
        maxWidth: "100%",
        maxHeight: "100%",
        color: "var(--text)",
      }}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <div class="modal-sheet">
        <header class="modal-header">
          <h2 class="modal-title" id="group-switcher-heading">
            Мои группы
          </h2>

          <button type="button" class="btn btn-ghost" onClick={onClose}>
            Закрыть
          </button>
        </header>

        <div class="group-option-list">
          {groups.map((group) => {
            const current = group.id === currentGroupId;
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
                <span class="group-option-main">
                  <span class="group-option-title">
                    {group.title || `Группа #${group.id}`}
                  </span>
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
      </div>
    </dialog>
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
              {(accessibleGroups ?? []).map((group) => (
                <button
                  key={group.id}
                  type="button"
                  class="group-option"
                  onClick={() => {
                    hapticImpact("light");
                    handleSelectGroup(group.id);
                  }}
                >
                  <span class="group-option-main">
                    <span class="group-option-title">
                      {group.title || `Группа #${group.id}`}
                    </span>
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
              ))}
            </div>
          )}
        </div>
      </main>
    );
  }

  return (
    <GroupApp
      key={selectedGroupId}
      groupId={selectedGroupId}
      expenseId={selectedExpenseId}
      accessibleGroups={accessibleGroups}
      onSelectGroup={handleSelectGroup}
      onSyncGroupSummary={handleSyncGroupSummary}
    />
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

  const [form, setForm] = useState<ExpenseFormState | null>(null);
  const [formDirty, setFormDirty] = useState(false);
  const [formBusy, setFormBusy] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsBusy, setSettingsBusy] = useState(false);
  const [groupSwitcherOpen, setGroupSwitcherOpen] = useState(false);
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
    const overlayActive = form !== null || settingsOpen || groupSwitcherOpen;

    setBackButton(overlayActive, () => {
      if (groupSwitcherOpen) {
        setGroupSwitcherOpen(false);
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
        return;
      }

      if (settingsOpen && !settingsBusy) {
        closeSettings();
      }
    });

    return () => setBackButton(false);
  }, [
    form,
    formDirty,
    formBusy,
    closeForm,
    settingsOpen,
    settingsBusy,
    closeSettings,
    groupSwitcherOpen,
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
      if (!previous) {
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

        {groupSwitcherOpen && accessibleGroups && (
          <GroupSwitcherModal
            groups={accessibleGroups}
            currentGroupId={groupId}
            onSelect={onSelectGroup}
            onClose={() => setGroupSwitcherOpen(false)}
          />
        )}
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
      hapticImpact("light");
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

  const showGroupSwitcher =
    !hideBottomNav &&
    accessibleGroups !== null &&
    accessibleGroups.length > 1;
  const currentGroupLabel =
    bootstrap.group.title ||
    accessibleGroups?.find((g) => g.id === groupId)?.title ||
    `Группа #${groupId}`;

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
              <svg
                class="group-switcher-icon"
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" />
                <circle cx="9" cy="7" r="4" />
                <path d="M22 21v-2a4 4 0 0 0-3-3.87" />
                <path d="M16 3.13a4 4 0 0 1 0 7.75" />
              </svg>
              <span class="group-switcher-name">{currentGroupLabel}</span>
            </span>

            <span class="group-switcher-right">
              <span>{accessibleGroups.length}</span>
              <svg
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="m6 9 6 6 6-6" />
              </svg>
            </span>
          </button>
        </div>
      )}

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

      {groupSwitcherOpen && accessibleGroups && (
        <GroupSwitcherModal
          groups={accessibleGroups}
          currentGroupId={groupId}
          onSelect={onSelectGroup}
          onClose={() => setGroupSwitcherOpen(false)}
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

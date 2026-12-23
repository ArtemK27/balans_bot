import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "preact/hooks";

import { ApiError, fetchReceiptBlobUrl } from "../api";
import { hapticImpact } from "../telegram";

import type {
  ExpenseDTO,
  SplitMode,
  TripDetailResponse,
} from "../types";

import {
  formatDayKey,
  formatDayLabel,
  formatPersons,
  formatRubles,
  formatTime,
} from "../utils/money";

interface ExpensesScreenProps {
  groupId: number;
  tripDetail: TripDetailResponse;
  initialExpenseId: number | null;
  onConsumeInitialExpense: () => void;
  reviewOnly: boolean;
  onReviewOnlyChange: (value: boolean) => void;
  onAddExpense: () => void;
  onEditExpense: (expense: ExpenseDTO) => void;
  onDeleteExpense: (expense: ExpenseDTO) => Promise<void>;
  onToast: (msg: string) => void;
}

interface ReceiptProps {
  groupId: number;
  expense: ExpenseDTO;
  onClose: () => void;
}

const splitModeLabels: Record<SplitMode, string> = {
  by_family_auto: "По семьям",
  selected: "Выбранные семьи",
  custom_weights: "Свои доли",
  exact_amounts: "Точные суммы",
};

function buildShortMemberNames(
  members: ReadonlyArray<{ id: number; display_name: string }>,
): Map<number, string> {
  const parsed = members.map((member) => {
    const trimmed = member.display_name.trim();
    const parts = trimmed.split(/\s+/).filter(Boolean);
    const first = parts[0] ?? trimmed;
    const second = parts[1] ?? "";
    const initial = second ? Array.from(second)[0] : "";

    return {
      id: member.id,
      full: trimmed,
      first,
      firstKey: first.toLocaleLowerCase("ru"),
      initial,
      initialKey: initial.toLocaleLowerCase("ru"),
    };
  });

  const firstCounts = new Map<string, number>();
  for (const item of parsed) {
    firstCounts.set(item.firstKey, (firstCounts.get(item.firstKey) ?? 0) + 1);
  }

  const withInitialCounts = new Map<string, number>();
  for (const item of parsed) {
    if ((firstCounts.get(item.firstKey) ?? 0) > 1 && item.initial) {
      const key = `${item.firstKey}|${item.initialKey}`;
      withInitialCounts.set(key, (withInitialCounts.get(key) ?? 0) + 1);
    }
  }

  const result = new Map<number, string>();
  for (const item of parsed) {
    if ((firstCounts.get(item.firstKey) ?? 0) <= 1 || !item.initial) {
      result.set(item.id, item.first);
      continue;
    }

    const key = `${item.firstKey}|${item.initialKey}`;
    if ((withInitialCounts.get(key) ?? 0) <= 1) {
      result.set(item.id, `${item.first} ${item.initial}.`);
    } else {
      result.set(item.id, item.full);
    }
  }

  return result;
}

function ReceiptModal({
  groupId,
  expense,
  onClose,
}: ReceiptProps) {
  const dialog = useRef<HTMLDialogElement>(null);

  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [zoomed, setZoomed] = useState(false);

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

      if (
        previous instanceof HTMLElement &&
        previous.isConnected
      ) {
        previous.focus({ preventScroll: true });
      }
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;

    let resource: string | undefined;

    setError("");
    setUrl("");
    setZoomed(false);

    void fetchReceiptBlobUrl(
      groupId,
      expense.trip_id,
      expense.id,
      signal,
    )
      .then((blobUrl) => {
        // Ответ может прийти уже после закрытия окна.
        if (signal.aborted) {
          URL.revokeObjectURL(blobUrl);
          return;
        }

        resource = blobUrl;
        setUrl(blobUrl);
      })
      .catch((cause: unknown) => {
        if (signal.aborted) {
          return;
        }

        setError(
          cause instanceof ApiError
            ? cause.detail
            : "Не удалось загрузить чек.",
        );
      });

    return () => {
      controller.abort();

      if (resource) {
        URL.revokeObjectURL(resource);
      }
    };
  }, [groupId, expense.trip_id, expense.id, attempt]);

  return (
    <dialog
      ref={dialog}
      class="modal-backdrop"
      aria-labelledby="receipt-heading"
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
          <h2 class="modal-title" id="receipt-heading">
            Фото чека
          </h2>

          <button
            type="button"
            class="btn btn-ghost"
            onClick={onClose}
          >
            Закрыть
          </button>
        </header>

        {error ? (
          <div class="stack" role="alert">
            <p>{error}</p>

            <button
              type="button"
              class="btn btn-secondary btn-block"
              onClick={() => {
                setAttempt((value) => value + 1);
              }}
            >
              Повторить
            </button>
          </div>
        ) : url ? (
          <>
            <div
              class={
                zoomed
                  ? "receipt-viewer zoomed"
                  : "receipt-viewer"
              }
            >
              <img
                class="receipt-photo"
                src={url}
                alt={`Чек за ${expense.description || "трату"}`}
                onError={() => {
                  setError("Не удалось открыть изображение.");
                }}
              />
            </div>

            <button
              type="button"
              class="btn btn-secondary btn-block"
              aria-pressed={zoomed}
              onClick={() => setZoomed((value) => !value)}
            >
              {zoomed ? "Уместить на экране" : "Увеличить фото"}
            </button>
          </>
        ) : (
          <div class="loading-state" role="status">
            <span class="spinner" aria-hidden="true" />
            <p>Загружаем чек…</p>
          </div>
        )}
      </div>
    </dialog>
  );
}

export function ExpensesScreen(props: ExpensesScreenProps) {
  const {
    groupId,
    tripDetail,
    initialExpenseId,
    onConsumeInitialExpense,
    reviewOnly,
    onReviewOnlyChange,
    onToast,
  } = props;

  const { expenses, members, trip } = tripDetail;

  const [query, setQuery] = useState("");
  const [payer, setPayer] = useState<number | null>(null);
  const [sortOrder, setSortOrder] = useState<"desc" | "asc">("desc");

  const [expanded, setExpanded] = useState<number | null>(
    initialExpenseId,
  );

  const [confirm, setConfirm] = useState<ExpenseDTO | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [receipt, setReceipt] = useState<ExpenseDTO | null>(null);

  const pending = useRef(false);
  const target = useRef<HTMLButtonElement>(null);

  const people = useMemo(
    () => new Map(members.map((member) => [member.id, member])),
    [members],
  );

  const shortNames = useMemo(
    () => buildShortMemberNames(members),
    [members],
  );

  const reviewCount = useMemo(
    () =>
      expenses.reduce(
        (count, expense) => count + (expense.needs_review ? 1 : 0),
        0,
      ),
    [expenses],
  );

  useEffect(() => {
    if (reviewOnly && reviewCount === 0) {
      onReviewOnlyChange(false);
    }
  }, [reviewOnly, reviewCount, onReviewOnlyChange]);

  const filtered = useMemo(() => {
    const text = query.trim().toLowerCase();

    return expenses
      .filter(
        (expense) =>
          (!reviewOnly || expense.needs_review) &&
          (payer === null || expense.payer_member_id === payer) &&
          expense.description.toLowerCase().includes(text),
      )
      .sort((a, b) =>
        sortOrder === "desc"
          ? b.spent_at - a.spent_at || b.id - a.id
          : a.spent_at - b.spent_at || a.id - b.id,
      );
  }, [expenses, payer, query, reviewOnly, sortOrder]);

  const filteredTotal = useMemo(
    () =>
      filtered.reduce(
        (sum, expense) => sum + expense.amount_kopecks,
        0,
      ),
    [filtered],
  );

  const groupedByDay = useMemo(() => {
    const nowTs = Math.floor(Date.now() / 1000);
    const groups: Array<{
      key: string;
      label: string;
      totalKopecks: number;
      items: ExpenseDTO[];
    }> = [];
    const byKey = new Map<string, (typeof groups)[number]>();

    for (const expense of filtered) {
      const key = formatDayKey(expense.spent_at, trip.timezone);
      let group = byKey.get(key);

      if (!group) {
        group = {
          key,
          label: formatDayLabel(expense.spent_at, trip.timezone, nowTs),
          totalKopecks: 0,
          items: [],
        };
        byKey.set(key, group);
        groups.push(group);
      }

      group.totalKopecks += expense.amount_kopecks;
      group.items.push(expense);
    }

    return groups;
  }, [filtered, trip.timezone]);

  useLayoutEffect(() => {
    if (initialExpenseId === null) {
      return;
    }

    const exists = expenses.some(
      (expense) => expense.id === initialExpenseId,
    );

    if (!exists) {
      onToast("Трата не найдена в активной поездке.");
      onConsumeInitialExpense();
      return;
    }

    if (
      expanded !== initialExpenseId ||
      query ||
      payer !== null ||
      reviewOnly
    ) {
      setQuery("");
      setPayer(null);
      onReviewOnlyChange(false);
      setExpanded(initialExpenseId);
      setConfirm(null);
      return;
    }

    target.current?.scrollIntoView({
      block: "start",
      behavior: "auto",
    });

    onConsumeInitialExpense();
  }, [
    initialExpenseId,
    expenses,
    expanded,
    query,
    payer,
    reviewOnly,
    onReviewOnlyChange,
    onConsumeInitialExpense,
    onToast,
  ]);

  function toggle(id: number | null): void {
    setExpanded(id);
    setConfirm(null);
  }

  function selectPayer(id: number | null): void {
    hapticImpact("light");
    setPayer(id);
    if (id === null) {
      onReviewOnlyChange(false);
    }
    toggle(null);
  }

  function resetFilters(): void {
    hapticImpact("light");
    setQuery("");
    setPayer(null);
    onReviewOnlyChange(false);
    toggle(null);
  }

  async function remove(expense: ExpenseDTO): Promise<void> {
    if (
      pending.current ||
      confirm !== expense ||
      !expense.can_edit
    ) {
      return;
    }

    hapticImpact("medium");
    pending.current = true;
    setDeleting(true);

    try {
      await props.onDeleteExpense(expense);
    } catch (cause: unknown) {
      onToast(
        cause instanceof ApiError
          ? cause.detail
          : "Не удалось удалить трату.",
      );
    } finally {
      pending.current = false;
      setConfirm(null);
      setDeleting(false);
    }
  }

  return (
    <main class="screen">
      <header class="screen-header">
        <div>
          <h1 class="page-title">Траты</h1>
          <p class="page-subtitle">{trip.name}</p>
        </div>

        <button
          type="button"
          class="btn btn-primary btn-sm"
          disabled={deleting || members.length === 0}
          onClick={props.onAddExpense}
        >
          + Добавить
        </button>
      </header>

      <div class="expenses-controls">
        <div class="search-sort-row">
          <div
            class={
              query.length > 0
                ? "search-field has-clear"
                : "search-field"
            }
          >
            <svg
              class="search-field-icon"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <circle cx="11" cy="11" r="7" />
              <path d="m20 20-3.5-3.5" />
            </svg>

            <input
              type="search"
              placeholder="Поиск по описанию"
              aria-label="Поиск по описанию"
              autoComplete="off"
              value={query}
              onInput={(event) => {
                setQuery(event.currentTarget.value);
                toggle(null);
              }}
            />

            {query.length > 0 && (
              <button
                type="button"
                class="search-clear"
                aria-label="Очистить поиск"
                onClick={() => {
                  setQuery("");
                  toggle(null);
                }}
              >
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
                  <path d="M18 6 6 18M6 6l12 12" />
                </svg>
              </button>
            )}
          </div>

          <button
            type="button"
            class="sort-toggle-btn"
            aria-pressed={sortOrder === "asc"}
            aria-label={
              sortOrder === "desc"
                ? "Сортировка: сначала новые. Переключить на старые"
                : "Сортировка: сначала старые. Переключить на новые"
            }
            title={
              sortOrder === "desc"
                ? "Сначала новые"
                : "Сначала старые"
            }
            onClick={() => {
              hapticImpact("light");
              setSortOrder((prev) => (prev === "desc" ? "asc" : "desc"));
              toggle(null);
            }}
          >
            {sortOrder === "desc" ? (
              <svg
                width="19"
                height="19"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="M3 6h11M3 12h7M3 18h4" />
                <path d="m17 18 3-3m-3 3-3-3m3 3V6" />
              </svg>
            ) : (
              <svg
                width="19"
                height="19"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="M3 6h4M3 12h7M3 18h11" />
                <path d="m17 6 3 3m-3-3-3 3m3-3v12" />
              </svg>
            )}
          </button>
        </div>

        <div
          class="chips-scroll"
          role="group"
          aria-label="Фильтры трат"
        >
          <button
            type="button"
            class="chip"
            aria-pressed={payer === null && !reviewOnly}
            onClick={() => selectPayer(null)}
          >
            Все
          </button>

          {reviewCount > 0 && (
            <button
              type="button"
              class="chip chip-warn"
              aria-pressed={reviewOnly}
              onClick={() => {
                hapticImpact("light");
                onReviewOnlyChange(!reviewOnly);
                toggle(null);
              }}
            >
              Уточнить ({reviewCount})
            </button>
          )}

          {members.map((member) => (
            <button
              type="button"
              class="chip"
              key={member.id}
              title={member.display_name}
              aria-label={`Фильтр: ${member.display_name}`}
              aria-pressed={payer === member.id}
              onClick={() => selectPayer(member.id)}
            >
              {shortNames.get(member.id) ?? member.display_name}
            </button>
          ))}
        </div>

        {(query.trim() || payer !== null || reviewOnly) && (
          <div class="section-heading">
            <span class="hint text-small" role="status">
              Найдено {filtered.length} из {expenses.length}
              {filtered.length > 0
                ? ` · ${formatRubles(filteredTotal)}`
                : ""}
            </span>

            <button
              type="button"
              class="btn btn-link btn-sm"
              onClick={resetFilters}
            >
              Сбросить
            </button>
          </div>
        )}
      </div>

      {filtered.length === 0 ? (
        <section class="card stack text-center">
          <h2 class="card-title">
            {expenses.length
              ? "Ничего не найдено"
              : "Пока нет трат"}
          </h2>

          <p class="hint" role="status">
            {expenses.length
              ? "Измените запрос или выберите другого плательщика."
              : members.length
                ? "Добавьте первую трату для расчёта балансов."
                : "Сначала добавьте участников поездки."}
          </p>

          {expenses.length > 0 && (
            <button
              type="button"
              class="btn btn-secondary btn-block"
              onClick={resetFilters}
            >
              Показать все траты
            </button>
          )}
        </section>
      ) : (
        <div class="expense-days">
          {groupedByDay.map((group) => (
            <section class="expense-day-group" key={group.key}>
              <div class="expense-group-header">
                <h2 class="expense-group-title">{group.label}</h2>
                <span class="expense-group-total">
                  {formatRubles(group.totalKopecks)}
                </span>
              </div>

              <div class="cards-list">
                {group.items.map((expense) => {
                  const open = expanded === expense.id;
                  const member = people.get(expense.payer_member_id);

                  const createdForAnother =
                    member !== undefined &&
                    member.user_id !== expense.created_by_user_id;

                  const detailsId = `expense-details-${expense.id}`;

                  return (
                    <article
                      class={
                        expense.split_mode !== "by_family_auto"
                          ? "card card-custom-split"
                          : "card"
                      }
                      key={expense.id}
                    >
                      <button
                        type="button"
                        class="row"
                        ref={
                          initialExpenseId === expense.id
                            ? target
                            : undefined
                        }
                        aria-expanded={open}
                        aria-controls={detailsId}
                        style={{
                          scrollMarginTop: "calc(var(--safe-top) + 16px)",
                        }}
                        onClick={() => {
                          hapticImpact("light");
                          toggle(open ? null : expense.id);
                        }}
                      >
                        <span class="row-main">
                          <span class="expense-top">
                            <span class="expense-description">
                              {expense.description || "Без описания"}
                            </span>

                            <span
                              class={
                                expense.amount_kopecks < 0
                                  ? "amount amount-pos"
                                  : "amount"
                              }
                            >
                              {formatRubles(expense.amount_kopecks)}
                            </span>
                          </span>

                          <span class="expense-subrow">
                            <span class="row-meta" style={{ marginTop: 0 }}>
                              {expense.payer_name}
                              {" · "}
                              <span class="expense-date">
                                {formatTime(
                                  expense.spent_at,
                                  trip.timezone,
                                )}
                              </span>
                            </span>

                            {expense.amount_kopecks < 0 && (
                              <span class="badge badge-success badge-xs">
                                Возврат
                              </span>
                            )}

                            {expense.needs_review && (
                              <span class="badge badge-warn badge-xs">
                                Уточнить
                              </span>
                            )}
                          </span>
                        </span>

                        <span class="row-chevron" aria-hidden="true">
                          <svg
                            class="expand-chevron"
                            width="18"
                            height="18"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            stroke-width="2"
                            stroke-linecap="round"
                            stroke-linejoin="round"
                          >
                            <path d="M6 9l6 6 6-6" />
                          </svg>
                        </span>
                      </button>

                      <div
                        class={open ? "collapsible is-open" : "collapsible"}
                        id={detailsId}
                        aria-hidden={!open}
                      >
                        <div class="collapsible-inner">
                          <div class="stack expense-details">
                            {(expense.split_mode !== "by_family_auto" ||
                              createdForAnother) && (
                              <div class="expense-details-meta">
                                {expense.split_mode !== "by_family_auto" && (
                                  <span>
                                    Способ деления:{" "}
                                    {splitModeLabels[expense.split_mode]}
                                  </span>
                                )}
                                {createdForAnother && (
                                  <span>
                                    Запись внёс {expense.creator_name}
                                  </span>
                                )}
                              </div>
                            )}

                            <div style={{ overflowX: "auto" }}>
                              <table class="alloc-table">
                                <caption class="sr-only">
                                  Распределение траты
                                  {" "}
                                  {expense.description}
                                </caption>

                                <thead>
                                  <tr>
                                    <th scope="col">Семья</th>

                                    <th scope="col" class="text-right">
                                      Доля
                                    </th>

                                    <th scope="col" class="text-right">
                                      Сумма
                                    </th>
                                  </tr>
                                </thead>

                                <tbody>
                                  {Object.entries(expense.allocations).map(
                                    ([key, amount]) => {
                                      const memberId = Number(key);
                                      const recipient = people.get(memberId);

                                      const weight =
                                        expense.weights_x100[memberId];

                                      return (
                                        <tr key={memberId}>
                                          <th scope="row">
                                            {recipient?.display_name ??
                                              `Семья №${memberId}`}
                                          </th>

                                          <td class="text-right">
                                            {weight == null
                                              ? "—"
                                              : formatPersons(weight)}
                                          </td>

                                          <td class="text-right amount">
                                            {formatRubles(amount)}
                                          </td>
                                        </tr>
                                      );
                                    },
                                  )}
                                </tbody>

                                <tfoot>
                                  <tr>
                                    <th scope="row" colSpan={2}>
                                      Итого
                                    </th>

                                    <td class="text-right amount">
                                      {formatRubles(expense.amount_kopecks)}
                                    </td>
                                  </tr>
                                </tfoot>
                              </table>
                            </div>

                            {expense.has_receipt_photo && (
                              <button
                                type="button"
                                class="btn btn-secondary btn-block"
                                disabled={deleting}
                                onClick={() => {
                                  hapticImpact("light");
                                  setReceipt(expense);
                                }}
                              >
                                Посмотреть фото чека
                              </button>
                            )}

                            {expense.can_edit &&
                              (confirm === expense ? (
                                <div class="alert alert-warn stack-sm">
                                  <p>
                                    {expense.amount_kopecks < 0
                                      ? "Удалить возврат на"
                                      : "Удалить трату на"}
                                    {" "}
                                    {formatRubles(expense.amount_kopecks)}?
                                  </p>

                                  <div class="button-row">
                                    <button
                                      type="button"
                                      class="btn btn-secondary"
                                      disabled={deleting}
                                      onClick={() => {
                                        hapticImpact("light");
                                        setConfirm(null);
                                      }}
                                    >
                                      Отмена
                                    </button>

                                    <button
                                      type="button"
                                      class="btn btn-danger"
                                      disabled={deleting}
                                      onClick={() => {
                                        void remove(expense);
                                      }}
                                    >
                                      {deleting ? "Удаляем…" : "Да, удалить"}
                                    </button>
                                  </div>
                                </div>
                              ) : (
                                <div class="button-row">
                                  <button
                                    type="button"
                                    class="btn btn-secondary"
                                    disabled={deleting}
                                    onClick={() => {
                                      hapticImpact("light");
                                      props.onEditExpense(expense);
                                    }}
                                  >
                                    Изменить
                                  </button>

                                  <button
                                    type="button"
                                    class="btn btn-danger-light"
                                    disabled={deleting}
                                    onClick={() => {
                                      hapticImpact("medium");
                                      setConfirm(expense);
                                    }}
                                  >
                                    Удалить
                                  </button>
                                </div>
                              ))}
                          </div>
                        </div>
                      </div>
                    </article>
                  );
                })}
              </div>
            </section>
          ))}
        </div>
      )}

      {receipt && (
        <ReceiptModal
          key={receipt.id}
          groupId={groupId}
          expense={receipt}
          onClose={() => setReceipt(null)}
        />
      )}
    </main>
  );
}

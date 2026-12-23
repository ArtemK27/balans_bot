import { useEffect, useMemo, useRef, useState } from "preact/hooks";

import {
  ApiError,
  downloadReportHtml,
  fetchReceiptBlobUrl,
  getTripDetail,
} from "../api";
import {
  copyText,
  hapticImpact,
  hapticNotification,
} from "../telegram";
import type {
  ExpenseDTO,
  SplitMode,
  TripDetailResponse,
  TripSummaryDTO,
} from "../types";
import {
  formatDayKey,
  formatDayLabel,
  formatPersons,
  formatRubles,
  formatTime,
  formatTransferCopy,
  roundKopecksToRubles,
} from "../utils/money";

export interface ArchiveScreenProps {
  groupId: number;
  closedTrips: TripSummaryDTO[];
  isAdmin: boolean;
  busy: boolean;
  activeTripName: string | null;
  onReopenTrip: (tripId: number) => Promise<void>;
  onToast: (msg: string) => void;
}

interface ArchiveDetailProps {
  groupId: number;
  summary: TripSummaryDTO;
  isAdmin: boolean;
  busy: boolean;
  activeTripName: string | null;
  onReopenTrip: (tripId: number) => Promise<void>;
  onBack: () => void;
  onToast: (msg: string) => void;
}

interface ArchivedExpenseProps {
  groupId: number;
  expense: ExpenseDTO;
  detail: TripDetailResponse;
  memberNames: Map<number, string>;
  payerUserId: number | undefined;
  expanded: boolean;
  onToggle: () => void;
  onOpenReceipt: () => void;
  onToast: (msg: string) => void;
}

interface ReceiptProps {
  groupId: number;
  tripId: number;
  expenseId: number;
  description: string;
  onClose: () => void;
}

const SPLIT_LABELS: Record<SplitMode, string> = {
  by_family_auto: "По семьям",
  selected: "Выбранные семьи",
  custom_weights: "Свои доли",
  exact_amounts: "Точные суммы",
};

function tripDateRange(trip: TripSummaryDTO): string {
  const nowTs = Math.floor(Date.now() / 1000);
  const startLabel = formatDayLabel(trip.start_at, trip.timezone, nowTs);

  if (trip.end_at === null) {
    return startLabel;
  }

  const startKey = formatDayKey(trip.start_at, trip.timezone);
  const endKey = formatDayKey(trip.end_at, trip.timezone);

  if (startKey === endKey) {
    return startLabel;
  }

  return `${startLabel} — ${formatDayLabel(trip.end_at, trip.timezone, nowTs)}`;
}

function describeError(reason: unknown): string {
  if (reason instanceof ApiError) {
    return reason.detail;
  }

  return reason instanceof Error
    ? reason.message
    : "Не удалось загрузить данные. Попробуйте ещё раз.";
}

function formatBalance(value: number): string {
  return formatRubles(value, { signed: true }).replace(/^-/, "−");
}

function balanceClass(value: number): string {
  const rounded = roundKopecksToRubles(value);
  return rounded > 0
    ? "amount-pos"
    : rounded < 0
      ? "amount-neg"
      : "amount-zero";
}

function Receipt({
  groupId,
  tripId,
  expenseId,
  description,
  onClose,
}: ReceiptProps) {
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [zoomed, setZoomed] = useState(false);

  const dialog = useRef<HTMLDivElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const closeCallback = useRef(onClose);
  closeCallback.current = onClose;

  useEffect(() => {
    const previousFocus = document.activeElement;
    const hadModal = document.body.classList.contains("modal-open");

    document.body.classList.add("modal-open");
    closeButton.current?.focus();

    function handleKey(event: KeyboardEvent): void {
      if (event.key === "Escape") {
        event.preventDefault();
        closeCallback.current();
        return;
      }

      if (event.key !== "Tab" || !dialog.current) {
        return;
      }

      const buttons = Array.from(
        dialog.current.querySelectorAll<HTMLButtonElement>(
          "button:not([disabled])",
        ),
      );

      if (buttons.length === 0) {
        return;
      }

      const first = buttons[0];
      const last = buttons[buttons.length - 1];

      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }

    document.addEventListener("keydown", handleKey);

    return () => {
      document.removeEventListener("keydown", handleKey);

      if (!hadModal) {
        document.body.classList.remove("modal-open");
      }

      if (previousFocus instanceof HTMLElement && previousFocus.isConnected) {
        previousFocus.focus({ preventScroll: true });
      }
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    let objectUrl: string | null = null;

    setUrl(null);
    setError("");
    setZoomed(false);

    async function load(): Promise<void> {
      try {
        const result = await fetchReceiptBlobUrl(
          groupId,
          tripId,
          expenseId,
          controller.signal,
        );

        if (controller.signal.aborted) {
          URL.revokeObjectURL(result);
          return;
        }

        objectUrl = result;
        setUrl(result);
      } catch (reason: unknown) {
        if (!controller.signal.aborted) {
          setError(describeError(reason));
        }
      }
    }

    void load();

    return () => {
      controller.abort();

      if (objectUrl !== null) {
        URL.revokeObjectURL(objectUrl);
        objectUrl = null;
      }
    };
  }, [groupId, tripId, expenseId, attempt]);

  return (
    <div
      class="modal-backdrop"
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        ref={dialog}
        class="modal-sheet"
        role="dialog"
        aria-modal="true"
        aria-label="Фото чека"
      >
        <div class="modal-handle" />

        <div class="modal-header">
          <div class="grow">
            <h2 class="modal-title">Фото чека</h2>
            <p class="hint">{description}</p>
          </div>

          <button
            ref={closeButton}
            type="button"
            class="modal-close"
            aria-label="Закрыть фото чека"
            onClick={onClose}
          >
            ×
          </button>
        </div>

        <div class="modal-body">
          {error ? (
            <div class="error-state" role="alert">
              <p>{error}</p>
              <button
                type="button"
                class="btn btn-secondary"
                onClick={() => setAttempt((value) => value + 1)}
              >
                Повторить загрузку
              </button>
            </div>
          ) : url ? (
            <div class={`receipt-viewer${zoomed ? " zoomed" : ""}`}>
              <img
                class="receipt-image"
                src={url}
                alt={`Чек по трате «${description}»`}
                onClick={() => setZoomed((value) => !value)}
                onError={() => setError("Не удалось отобразить фотографию чека.")}
              />
            </div>
          ) : (
            <div class="loading-state" role="status">
              <span class="spinner" />
              <p>Загружаем фотографию…</p>
            </div>
          )}
        </div>

        <div class="modal-footer">
          {url && !error && (
            <button
              type="button"
              class="btn btn-secondary"
              aria-pressed={zoomed}
              onClick={() => setZoomed((value) => !value)}
            >
              {zoomed ? "Уменьшить" : "Увеличить"}
            </button>
          )}

          <button
            type="button"
            class="btn btn-primary"
            onClick={onClose}
          >
            Закрыть
          </button>
        </div>
      </div>
    </div>
  );
}

function ArchivedExpense({
  expense,
  detail,
  memberNames,
  payerUserId,
  expanded,
  onToggle,
  onOpenReceipt,
  onToast,
}: ArchivedExpenseProps) {
  const allocations = Object.entries(expense.allocations)
    .map(([id, amount]) => ({
      memberId: Number(id),
      amount,
    }))
    .sort((a, b) => b.amount - a.amount || a.memberId - b.memberId);

  const enteredForAnother =
    payerUserId !== undefined && payerUserId !== expense.created_by_user_id;

  const detailsId = `archive-expense-${expense.id}`;

  async function copyAmount(): Promise<void> {
    const { clipboard, display } = formatTransferCopy(expense.amount_kopecks);
    const copied = await copyText(clipboard);

    if (copied) {
      hapticImpact("medium");
      onToast(`${display} скопировано`);
    } else {
      onToast("Не удалось скопировать сумму.");
    }
  }

  return (
    <article
      class={
        expense.split_mode !== "by_family_auto"
          ? "card card-custom-split"
          : "card"
      }
    >
      <button
        type="button"
        class="row"
        aria-expanded={expanded}
        aria-controls={detailsId}
        onClick={() => {
          hapticImpact("light");
          onToggle();
        }}
      >
        <span class="row-main">
          <span class="expense-top">
            <span class="expense-description">
              {expense.description || "Без описания"}
            </span>

            <span
              class={
                expense.amount_kopecks < 0 ? "amount amount-pos" : "amount"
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
                {formatTime(expense.spent_at, detail.trip.timezone)}
              </span>
            </span>

            {expense.amount_kopecks < 0 && (
              <span class="badge badge-success badge-xs">Возврат</span>
            )}

            {expense.needs_review && (
              <span class="badge badge-warn badge-xs">Уточнить</span>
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
        id={detailsId}
        class={expanded ? "collapsible is-open" : "collapsible"}
        aria-hidden={!expanded}
      >
        <div class="collapsible-inner">
          <div class="stack expense-details">
            {(expense.split_mode !== "by_family_auto" || enteredForAnother) && (
              <div class="expense-details-meta">
                {expense.split_mode !== "by_family_auto" && (
                  <span>
                    Способ деления: {SPLIT_LABELS[expense.split_mode]}
                  </span>
                )}
                {enteredForAnother && (
                  <span>Запись внёс {expense.creator_name}</span>
                )}
              </div>
            )}

            {allocations.length === 0 ? (
              <p class="hint">Данные о распределении отсутствуют.</p>
            ) : (
              <div style={{ overflowX: "auto" }}>
                <table class="alloc-table">
                  <caption class="sr-only">
                    Распределение траты {expense.description}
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
                    {allocations.map(({ memberId, amount }) => {
                      const weight = expense.weights_x100[memberId];

                      return (
                        <tr key={memberId}>
                          <th scope="row">
                            {memberNames.get(memberId) ?? `Семья №${memberId}`}
                          </th>

                          <td class="text-right">
                            {weight == null ? "—" : formatPersons(weight)}
                          </td>

                          <td class="text-right amount">
                            {formatRubles(amount)}
                          </td>
                        </tr>
                      );
                    })}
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
            )}

            <div class="button-row">
              <button
                type="button"
                class="btn btn-secondary btn-sm"
                onClick={() => void copyAmount()}
              >
                Копировать сумму
              </button>

              {expense.has_receipt_photo && (
                <button
                  type="button"
                  class="btn btn-secondary btn-sm"
                  onClick={onOpenReceipt}
                >
                  Фото чека
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </article>
  );
}

function ArchiveDetail({
  groupId,
  summary,
  isAdmin,
  busy,
  activeTripName,
  onReopenTrip,
  onBack,
  onToast,
}: ArchiveDetailProps) {
  const [detail, setDetail] = useState<TripDetailResponse | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState("");
  const [confirmReopen, setConfirmReopen] = useState(false);
  const [expandedId, setExpandedId] = useState<number | null>(null);
  const [sortOrder, setSortOrder] = useState<"desc" | "asc">("desc");
  const [receiptExpense, setReceiptExpense] = useState<ExpenseDTO | null>(null);

  const downloadController = useRef<AbortController | null>(null);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;

    return () => {
      mounted.current = false;
      downloadController.current?.abort();
      downloadController.current = null;
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();

    setDetail(null);
    setError("");
    setExpandedId(null);
    setSortOrder("desc");
    setReceiptExpense(null);

    async function load(): Promise<void> {
      try {
        const result = await getTripDetail(
          groupId,
          summary.id,
          controller.signal,
        );

        if (controller.signal.aborted) {
          return;
        }

        if (result.trip.id !== summary.id || result.trip.status !== "closed") {
          throw new Error("Поездка больше недоступна в архиве.");
        }

        setDetail(result);
      } catch (reason: unknown) {
        if (!controller.signal.aborted) {
          setError(describeError(reason));
        }
      }
    }

    void load();

    return () => controller.abort();
  }, [groupId, summary.id, attempt]);

  async function download(): Promise<void> {
    if (downloadController.current || !detail) {
      return;
    }

    const controller = new AbortController();
    downloadController.current = controller;

    setDownloading(true);
    setDownloadError("");

    try {
      await downloadReportHtml(groupId, detail.trip.id, controller.signal);

      if (!controller.signal.aborted && mounted.current) {
        hapticNotification("success");
        onToast("Отчёт передан на скачивание.");
      }
    } catch (reason: unknown) {
      if (!controller.signal.aborted && mounted.current) {
        const message = describeError(reason);
        setDownloadError(message);
        hapticNotification("error");
        onToast(message);
      }
    } finally {
      if (downloadController.current === controller) {
        downloadController.current = null;
      }

      if (mounted.current) {
        setDownloading(false);
      }
    }
  }

  async function handleReopen(): Promise<void> {
    if (busy || !detail || activeTripName !== null) {
      return;
    }

    setConfirmReopen(false);
    await onReopenTrip(detail.trip.id);
  }

  async function copyTransfer(amount: number): Promise<void> {
    const { clipboard, display } = formatTransferCopy(amount);
    const copied = await copyText(clipboard);

    if (!mounted.current) {
      return;
    }

    if (copied) {
      hapticImpact("medium");
      onToast(`${display} скопировано`);
    } else {
      hapticNotification("warning");
      onToast("Не удалось скопировать сумму.");
    }
  }

  const trip = detail?.trip ?? summary;

  const memberNames = useMemo(
    () =>
      new Map(
        (detail?.members ?? []).map(
          (member) => [member.id, member.display_name] as const,
        ),
      ),
    [detail?.members],
  );

  const memberUserIds = useMemo(
    () =>
      new Map(
        (detail?.members ?? []).map(
          (member) => [member.id, member.user_id] as const,
        ),
      ),
    [detail?.members],
  );

  const groupedByDay = useMemo(() => {
    if (!detail) {
      return [];
    }

    const sorted = [...detail.expenses].sort((a, b) =>
      sortOrder === "desc"
        ? b.spent_at - a.spent_at || b.id - a.id
        : a.spent_at - b.spent_at || a.id - b.id,
    );
    const nowTs = Math.floor(Date.now() / 1000);
    const groups: Array<{
      key: string;
      label: string;
      totalKopecks: number;
      items: ExpenseDTO[];
    }> = [];
    const byKey = new Map<string, (typeof groups)[number]>();

    for (const expense of sorted) {
      const key = formatDayKey(expense.spent_at, detail.trip.timezone);
      let group = byKey.get(key);

      if (!group) {
        group = {
          key,
          label: formatDayLabel(expense.spent_at, detail.trip.timezone, nowTs),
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
  }, [detail, sortOrder]);

  return (
    <main class="screen">
      <button
        type="button"
        class="btn btn-link archive-back-btn"
        disabled={busy}
        onClick={onBack}
      >
        <svg
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2.2"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <path d="m15 18-6-6 6-6" />
        </svg>
        К списку поездок
      </button>

      {error ? (
        <div class="card error-state" role="alert">
          <h2>Не удалось открыть поездку</h2>
          <p>{error}</p>
          <button
            type="button"
            class="btn btn-primary"
            onClick={() => setAttempt((value) => value + 1)}
          >
            Повторить
          </button>
        </div>
      ) : !detail ? (
        <div class="stack" role="status" aria-label="Загружаем расчёты поездки">
          <span class="sr-only">Загружаем расчёты поездки…</span>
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
        </div>
      ) : (
        <>
          <section class="hero-card">
            <div class="hero-header wrap">
              <div class="grow">
                <h1 class="hero-title">{trip.name}</h1>
                <p class="hero-dates">{tripDateRange(trip)}</p>
              </div>

              <span class="badge badge-closed">Завершена</span>
            </div>

            <div>
              <div class="hero-label">Общий бюджет</div>
              <div class="total-amount">
                {formatRubles(detail.total_kopecks)}
              </div>
            </div>

            <div class="hero-stats stats-grid">
              <div class="stat">
                <span class="stat-label">Семей</span>
                <strong class="stat-value">{detail.members.length}</strong>
              </div>
              <div class="stat">
                <span class="stat-label">Трат</span>
                <strong class="stat-value">{detail.expenses.length}</strong>
              </div>
            </div>

            <div class="archive-hero-actions">
              <button
                type="button"
                class="btn btn-primary btn-block"
                disabled={downloading || busy}
                onClick={() => void download()}
              >
                {downloading ? "Загрузка отчёта…" : "Скачать balans.html"}
              </button>

              {downloadError && (
                <div class="alert-error" role="alert">
                  {downloadError}
                </div>
              )}

              {isAdmin &&
                (confirmReopen ? (
                  <div class="alert-info stack-sm">
                    <strong>Вернуть «{trip.name}» в активные?</strong>
                    <p>
                      Снова откроется добавление и правка трат, а в чат придёт
                      уведомление.
                    </p>
                    <div class="button-row">
                      <button
                        type="button"
                        class="btn btn-secondary"
                        disabled={busy}
                        onClick={() => setConfirmReopen(false)}
                      >
                        Отмена
                      </button>
                      <button
                        type="button"
                        class="btn btn-primary"
                        disabled={busy}
                        onClick={() => void handleReopen()}
                      >
                        {busy ? "Возвращаем…" : "Да, вернуть"}
                      </button>
                    </div>
                  </div>
                ) : (
                  <>
                    <button
                      type="button"
                      class="btn btn-secondary btn-block"
                      disabled={busy || downloading || activeTripName !== null}
                      onClick={() => {
                        setConfirmReopen(true);
                        hapticImpact("medium");
                      }}
                    >
                      {busy ? "Возвращаем…" : "Вернуть в активные"}
                    </button>
                    {activeTripName !== null && (
                      <p class="hint">
                        Сначала завершите активную поездку «{activeTripName}».
                      </p>
                    )}
                  </>
                ))}
            </div>
          </section>

          <section class="section">
            <div class="section-heading">
              <h2 class="section-title">Кто кому должен</h2>

              {detail.transfers.length > 0 && (
                <span class="badge badge-muted">
                  {detail.transfers.length}
                </span>
              )}
            </div>

            {detail.transfers.length > 0 ? (
              <div class="list">
                {detail.transfers.map((transfer, index) => {
                  const involvesMe =
                    detail.viewer_member_id !== null &&
                    (transfer.from_member_id === detail.viewer_member_id ||
                      transfer.to_member_id === detail.viewer_member_id);

                  const transferDisplay = formatTransferCopy(
                    transfer.amount_kopecks,
                  ).display;

                  return (
                    <button
                      type="button"
                      key={`${transfer.from_member_id}-${transfer.to_member_id}-${index}`}
                      class={
                        involvesMe
                          ? "row transfer-row transfer-row-self"
                          : "row transfer-row"
                      }
                      aria-label={
                        `${transfer.from_name} переводит ` +
                        `${transfer.to_name} ` +
                        `${transferDisplay}. ` +
                        "Копировать сумму"
                      }
                      onClick={() => void copyTransfer(transfer.amount_kopecks)}
                    >
                      <span class="transfer-names">
                        <span>{transfer.from_name}</span>

                        <span class="transfer-to">
                          <span class="transfer-arrow" aria-hidden="true">
                            →
                          </span>

                          <span>{transfer.to_name}</span>
                        </span>
                      </span>

                      <span class="row-right">
                        <span class="transfer-amount">
                          {transferDisplay}
                        </span>

                        <span class="copy-cue">
                          <svg
                            width="13"
                            height="13"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            stroke-width="2"
                            stroke-linecap="round"
                            stroke-linejoin="round"
                            aria-hidden="true"
                          >
                            <rect
                              x="9"
                              y="9"
                              width="11"
                              height="11"
                              rx="2"
                            />
                            <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
                          </svg>
                          Копировать
                        </span>
                      </span>
                    </button>
                  );
                })}
              </div>
            ) : (
              <div class="card">
                <p class="hint">Все рассчитались. Переводы не нужны.</p>
              </div>
            )}
          </section>

          <section class="section">
            <div class="section-heading">
              <h2 class="section-title">Балансы семей</h2>
            </div>

            {detail.members.length > 0 ? (
              <div class="list">
                {detail.members.map((member) => (
                  <div key={member.id} class="row">
                    <div class="row-main">
                      <div class="row-title">
                        <span>{member.display_name}</span>
                        {member.id === detail.viewer_member_id && (
                          <span class="badge badge-info badge-xs">вы</span>
                        )}
                      </div>

                      <div class="row-meta">
                        Доля {formatRubles(member.share_kopecks)}
                      </div>
                    </div>

                    <div class="row-right">
                      <span class={balanceClass(member.balance_kopecks)}>
                        {formatBalance(member.balance_kopecks)}
                      </span>

                      <span class="row-meta">
                        {roundKopecksToRubles(member.balance_kopecks) > 0
                          ? "к получению"
                          : roundKopecksToRubles(member.balance_kopecks) < 0
                            ? "к оплате"
                            : "в нуле"}
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <div class="card">
                <p class="hint">В поездке нет семей.</p>
              </div>
            )}
          </section>

          <section class="section">
            <div class="section-heading">
              <div class="inline">
                <h2 class="section-title">Траты</h2>
                <span class="badge badge-muted">{detail.expenses.length}</span>
              </div>

              {detail.expenses.length > 1 && (
                <button
                  type="button"
                  class="sort-link-btn"
                  aria-pressed={sortOrder === "asc"}
                  aria-label={
                    sortOrder === "desc"
                      ? "Сначала новые. Переключить на старые"
                      : "Сначала старые. Переключить на новые"
                  }
                  onClick={() => {
                    hapticImpact("light");
                    setSortOrder((prev) => (prev === "desc" ? "asc" : "desc"));
                    setExpandedId(null);
                  }}
                >
                  {sortOrder === "desc" ? "Новые ↓" : "Старые ↑"}
                </button>
              )}
            </div>

            {groupedByDay.length === 0 ? (
              <div class="card">
                <p class="hint">В этой поездке нет трат.</p>
              </div>
            ) : (
              <div class="expense-days">
                {groupedByDay.map((group) => (
                  <div class="expense-day-group" key={group.key}>
                    <div class="expense-group-header">
                      <h3 class="expense-group-title">{group.label}</h3>
                      <span class="expense-group-total">
                        {formatRubles(group.totalKopecks)}
                      </span>
                    </div>

                    <div class="cards-list">
                      {group.items.map((expense) => (
                        <ArchivedExpense
                          key={expense.id}
                          groupId={groupId}
                          expense={expense}
                          detail={detail}
                          memberNames={memberNames}
                          payerUserId={memberUserIds.get(
                            expense.payer_member_id,
                          )}
                          expanded={expandedId === expense.id}
                          onToggle={() =>
                            setExpandedId((prev) =>
                              prev === expense.id ? null : expense.id,
                            )
                          }
                          onOpenReceipt={() => setReceiptExpense(expense)}
                          onToast={onToast}
                        />
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>

          {receiptExpense && (
            <Receipt
              groupId={groupId}
              tripId={detail.trip.id}
              expenseId={receiptExpense.id}
              description={receiptExpense.description}
              onClose={() => setReceiptExpense(null)}
            />
          )}
        </>
      )}
    </main>
  );
}

export function ArchiveScreen(props: ArchiveScreenProps) {
  return <ArchiveContent key={props.groupId} {...props} />;
}

function ArchiveContent({
  groupId,
  closedTrips,
  isAdmin,
  busy,
  activeTripName,
  onReopenTrip,
  onToast,
}: ArchiveScreenProps) {
  const [selectedId, setSelectedId] = useState<number | null>(null);

  const trips = closedTrips
    .filter((trip) => trip.status === "closed")
    .sort(
      (a, b) =>
        (b.end_at ?? b.start_at) - (a.end_at ?? a.start_at) ||
        b.id - a.id,
    );

  const selected = trips.find((trip) => trip.id === selectedId);

  useEffect(() => {
    if (
      selectedId !== null &&
      !closedTrips.some(
        (trip) => trip.id === selectedId && trip.status === "closed",
      )
    ) {
      setSelectedId(null);
    }
  }, [closedTrips, selectedId]);

  if (selected) {
    return (
      <ArchiveDetail
        key={selected.id}
        groupId={groupId}
        summary={selected}
        isAdmin={isAdmin}
        busy={busy}
        activeTripName={activeTripName}
        onReopenTrip={onReopenTrip}
        onBack={() => {
          setSelectedId(null);
          window.scrollTo(0, 0);
        }}
        onToast={onToast}
      />
    );
  }

  return (
    <main class="screen">
      <header class="screen-header">
        <div>
          <h1 class="page-title">Архив</h1>
          <p class="page-subtitle">Завершённые поездки</p>
        </div>
      </header>

      {trips.length === 0 ? (
        <div class="card empty-state">
          <h2>Архив пока пуст</h2>
          <p>
            После завершения поездки здесь появятся расходы, балансы семей
            и отчёт для скачивания.
          </p>
        </div>
      ) : (
        <div class="list">
          {trips.map((trip) => (
            <button
              key={trip.id}
              type="button"
              class="row"
              onClick={() => {
                hapticImpact();
                setSelectedId(trip.id);
                window.scrollTo(0, 0);
              }}
            >
              <span class="row-main">
                <span class="row-title">{trip.name}</span>
                <span class="row-subtitle">{tripDateRange(trip)}</span>
              </span>

              <span class="row-chevron" aria-hidden="true">
                <svg
                  width="18"
                  height="18"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path d="m9 6 6 6-6 6" />
                </svg>
              </span>
            </button>
          ))}
        </div>
      )}
    </main>
  );
}

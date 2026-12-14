import { useEffect, useRef, useState } from "preact/hooks";

import {
  ApiError,
  downloadReportHtml,
  fetchReceiptBlobUrl,
  getTripDetail,
} from "../api";
import { copyText, hapticImpact, hapticNotification } from "../telegram";
import type {
  ExpenseDTO,
  SplitMode,
  TripDetailResponse,
  TripSummaryDTO,
} from "../types";
import {
  formatPersons,
  formatRubles,
  formatTimestamp,
  kopecksToInput,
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
  by_family_auto: "По активным семьям",
  selected: "Выбранные семьи",
  custom_weights: "Свои доли",
  exact_amounts: "Точные суммы",
};

function tripDates(trip: TripSummaryDTO): string {
  const start = formatTimestamp(trip.start_at, trip.timezone);

  if (trip.end_at === null) {
    return start;
  }

  return `${start} — ${formatTimestamp(trip.end_at, trip.timezone)}`;
}

function describeError(reason: unknown): string {
  if (reason instanceof ApiError) {
    return reason.detail;
  }

  return reason instanceof Error
    ? reason.message
    : "Не удалось загрузить данные. Попробуйте ещё раз.";
}

function balanceClass(value: number): string {
  return value > 0
    ? "amount-pos"
    : value < 0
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
  groupId,
  expense,
  detail,
  onToast,
}: ArchivedExpenseProps) {
  const [expanded, setExpanded] = useState(false);
  const [receiptOpen, setReceiptOpen] = useState(false);

  const memberNames = new Map(
    detail.members.map((member) => [member.id, member.display_name] as const),
  );

  const allocations = Object.entries(expense.allocations)
    .map(([id, amount]) => ({
      memberId: Number(id),
      amount,
    }))
    .sort((a, b) => b.amount - a.amount || a.memberId - b.memberId);

  const payer = detail.members.find(
    (member) => member.id === expense.payer_member_id,
  );

  const enteredForAnother =
    payer !== undefined && payer.user_id !== expense.created_by_user_id;

  async function copyAmount(): Promise<void> {
    const copied = await copyText(
      kopecksToInput(expense.amount_kopecks).replace(".", ","),
    );

    onToast(copied ? "Сумма скопирована." : "Не удалось скопировать сумму.");
  }

  return (
    <article class="card stack-sm">
      <button
        type="button"
        class="row full-width"
        aria-expanded={expanded}
        aria-controls={`archive-expense-${expense.id}`}
        onClick={() => {
          hapticImpact();
          setExpanded((value) => !value);
        }}
      >
        <div class="row-main">
          <div class="row-title expense-description">
            {expense.description}
          </div>
          <div class="row-subtitle">
            {expense.payer_name}
            {expense.has_receipt_photo ? " · Есть чек" : ""}
          </div>
          {expense.needs_review && (
            <div class="expense-subrow">
              <span class="badge badge-warn badge-xs">Уточнить</span>
            </div>
          )}
          <div class="expense-date">
            {formatTimestamp(expense.spent_at, detail.trip.timezone)}
          </div>
        </div>

        <div class="row-end">
          <strong class="row-amount">
            {formatRubles(expense.amount_kopecks)}
          </strong>
          <span class="row-chevron" aria-hidden="true">
            {expanded ? "⌃" : "⌄"}
          </span>
        </div>
      </button>

      {expanded && (
        <div id={`archive-expense-${expense.id}`} class="stack-sm">
          <hr />

          <div class="preview-row">
            <span class="muted">Оплатил(а)</span>
            <strong>{expense.payer_name}</strong>
          </div>

          {enteredForAnother && (
            <p class="hint">
              {expense.creator_name} внёс(ла) за {expense.payer_name}
            </p>
          )}

          <p class="field-label">{SPLIT_LABELS[expense.split_mode]}</p>

          <div class="live-preview">
            {allocations.length === 0 ? (
              <p class="muted">Данные о распределении отсутствуют.</p>
            ) : (
              <>
                {allocations.map(({ memberId, amount }) => {
                  const weight = expense.weights_x100[memberId];

                  return (
                    <div key={memberId} class="preview-row">
                      <span>
                        {memberNames.get(memberId) ?? `Семья №${memberId}`}
                        {weight !== undefined &&
                          expense.split_mode !== "exact_amounts" && (
                            <small class="muted">
                              {" "}· {formatPersons(weight)}
                            </small>
                          )}
                      </span>
                      <strong>{formatRubles(amount)}</strong>
                    </div>
                  );
                })}

                <div class="preview-total">
                  <span>Итого</span>
                  <strong>{formatRubles(expense.amount_kopecks)}</strong>
                </div>
              </>
            )}
          </div>

          <div class="button-row">
            <button
              type="button"
              class="btn btn-secondary"
              onClick={() => void copyAmount()}
            >
              Копировать сумму
            </button>

            {expense.has_receipt_photo && (
              <button
                type="button"
                class="btn btn-outline"
                onClick={() => setReceiptOpen(true)}
              >
                Фото чека
              </button>
            )}
          </div>
        </div>
      )}

      {receiptOpen && (
        <Receipt
          groupId={groupId}
          tripId={detail.trip.id}
          expenseId={expense.id}
          description={expense.description}
          onClose={() => setReceiptOpen(false)}
        />
      )}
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
    const copied = await copyText(kopecksToInput(amount).replace(".", ","));

    if (!mounted.current) {
      return;
    }

    if (copied) {
      hapticNotification("success");
      onToast(`Скопировано ${formatRubles(amount)}.`);
    } else {
      hapticNotification("warning");
      onToast("Не удалось скопировать сумму.");
    }
  }

  const trip = detail?.trip ?? summary;

  const expenses = detail
    ? [...detail.expenses].sort(
        (a, b) => b.spent_at - a.spent_at || b.id - a.id,
      )
    : [];

  return (
    <section class="screen">
      <button
        type="button"
        class="btn btn-ghost"
        disabled={busy}
        onClick={onBack}
      >
        ← К списку поездок
      </button>

      <header class="screen-header">
        <div>
          <h1 class="page-title">{trip.name}</h1>
          <p class="page-subtitle">{tripDates(trip)}</p>
          <p class="hint">{trip.timezone} · Только просмотр</p>
        </div>
        <span class="badge badge-closed">Завершена</span>
      </header>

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
        <div class="card loading-state" role="status">
          <span class="spinner" />
          <p>Загружаем расчёты поездки…</p>
        </div>
      ) : (
        <>
          <div class="hero-card">
            <div class="hero-header">
              <span class="hero-label">Общий бюджет</span>
            </div>

            <div class="hero-amount">
              {formatRubles(detail.total_kopecks)}
            </div>

            <div class="hero-stats">
              <div class="stat">
                <span class="stat-label">Семей</span>
                <strong class="stat-value">{detail.members.length}</strong>
              </div>
              <div class="stat">
                <span class="stat-label">Трат</span>
                <strong class="stat-value">{detail.expenses.length}</strong>
              </div>
            </div>
          </div>

          <button
            type="button"
            class="btn btn-primary btn-block"
            disabled={downloading || busy}
            onClick={() => void download()}
          >
            {downloading ? "Загрузка отчёта…" : "Скачать balans.html"}
          </button>

          {downloadError && (
            <div class="alert-error" role="alert">{downloadError}</div>
          )}

          {isAdmin && (
            <div class="stack-sm">
              {confirmReopen ? (
                <div class="alert-info stack-sm">
                  <strong>Вернуть «{trip.name}» в активные?</strong>
                  <p>
                    Откроется добавление и редактирование трат, а участники
                    получат уведомление в чат.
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
                      Чтобы вернуть поездку, сначала завершите активную «{activeTripName}».
                    </p>
                  )}
                </>
              )}
            </div>
          )}

          <div class="card stack">
            <h2 class="card-title">Кто кому должен</h2>

            {detail.transfers.length === 0 ? (
              <div class="alert-success">
                Все расчёты сходятся. Переводы не требуются.
              </div>
            ) : (
              <>
                <p class="hint">Нажмите на сумму, чтобы скопировать её.</p>

                <div class="list">
                  {detail.transfers.map((transfer, index) => (
                    <div
                      key={`${transfer.from_member_id}-${transfer.to_member_id}-${index}`}
                      class="row transfer-row"
                    >
                      <div class="row-main transfer-names">
                        <strong>{transfer.from_name}</strong>
                        <span class="transfer-arrow" aria-hidden="true"> → </span>
                        <span class="sr-only"> переводит </span>
                        <strong>{transfer.to_name}</strong>
                      </div>

                      <button
                        type="button"
                        class="btn btn-ghost transfer-amount"
                        aria-label={`Скопировать ${formatRubles(transfer.amount_kopecks)}`}
                        onClick={() => void copyTransfer(transfer.amount_kopecks)}
                      >
                        {formatRubles(transfer.amount_kopecks)}
                      </button>
                    </div>
                  ))}
                </div>
              </>
            )}
          </div>

          <div class="card stack">
            <h2 class="card-title">Балансы семей</h2>

            <p class="hint">
              Положительный баланс — семье должны вернуть деньги.
              Отрицательный — семье нужно доплатить.
            </p>

            {detail.members.length === 0 ? (
              <p class="muted">В поездке нет семей.</p>
            ) : (
              <div class="list">
                {detail.members.map((member) => (
                  <div key={member.id} class="row">
                    <div class="row-main">
                      <div class="row-title">{member.display_name}</div>
                      <div class="row-subtitle">
                        Оплачено {formatRubles(member.paid_kopecks)}
                      </div>
                      <div class="row-subtitle">
                        Доля {formatRubles(member.share_kopecks)}
                      </div>
                    </div>

                    <div class="row-end">
                      <strong class={balanceClass(member.balance_kopecks)}>
                        {formatRubles(member.balance_kopecks, { signed: true })}
                      </strong>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div class="section stack">
            <div class="section-heading">
              <h2 class="section-title">Траты</h2>
              <span class="muted">{expenses.length}</span>
            </div>

            {expenses.length === 0 ? (
              <div class="card empty-state">
                <h3>Трат нет</h3>
                <p>В этой поездке не зарегистрированы расходы.</p>
              </div>
            ) : (
              <>
                <p class="hint">
                  Нажмите на трату, чтобы посмотреть распределение и чек.
                </p>

                {expenses.map((expense) => (
                  <ArchivedExpense
                    key={expense.id}
                    groupId={groupId}
                    expense={expense}
                    detail={detail}
                    onToast={onToast}
                  />
                ))}
              </>
            )}
          </div>

          <button
            type="button"
            class="btn btn-secondary btn-block"
            onClick={onBack}
          >
            ← К списку поездок
          </button>
        </>
      )}
    </section>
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
      !closedTrips.some((trip) => trip.id === selectedId && trip.status === "closed")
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
        onBack={() => setSelectedId(null)}
        onToast={onToast}
      />
    );
  }

  return (
    <section class="screen">
      <header class="screen-header">
        <div>
          <h1 class="page-title">Архив</h1>
          <p class="page-subtitle">Завершённые поездки и итоговые расчёты</p>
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
        <div class="card">
          <div class="list">
            {trips.map((trip) => (
              <button
                key={trip.id}
                type="button"
                class="row full-width"
                onClick={() => {
                  hapticImpact();
                  setSelectedId(trip.id);
                }}
              >
                <div class="row-main">
                  <div class="row-title">{trip.name}</div>
                  <div class="row-subtitle">{tripDates(trip)}</div>
                  <div class="row-meta">{trip.timezone}</div>
                </div>

                <span class="row-chevron" aria-hidden="true">›</span>
              </button>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}

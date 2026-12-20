import {
  copyText,
  hapticImpact,
} from "../telegram";

import type {
  BootstrapResponse,
  TripDetailResponse,
} from "../types";

import {
  formatPersonsLabel,
  formatRubles,
  formatTransferCopy,
  roundKopecksToRubles,
} from "../utils/money";

interface OverviewScreenProps {
  bootstrap: BootstrapResponse;
  tripDetail: TripDetailResponse | null;
  showGroupSwitcher: boolean;
  busy: boolean;
  onOpenAddExpense: () => void;
  onOpenJoin: () => void;
  onOpenCreateTrip: () => void;
  onOpenReviewExpenses: () => void;
  onToast: (msg: string) => void;
  onNavigateTab: (
    tab: "overview" | "expenses" | "trip" | "archive",
  ) => void;
}

interface BalanceProps {
  value: number;
}

function Balance({ value }: BalanceProps) {
  const rounded = roundKopecksToRubles(value);
  const className =
    rounded > 0
      ? "amount-pos"
      : rounded < 0
        ? "amount-neg"
        : "amount-zero";

  return (
    <span class={className}>
      {formatRubles(value, { signed: true }).replace(/^-/, "−")}
    </span>
  );
}

export function OverviewScreen(props: OverviewScreenProps) {
  const {
    bootstrap,
    tripDetail,
    showGroupSwitcher,
    busy,
    onToast,
    onNavigateTab,
  } = props;

  async function copyAmount(value: number): Promise<void> {
    const { clipboard, display } = formatTransferCopy(value);

    try {
      const copied = await copyText(clipboard);

      if (copied) {
        hapticImpact("medium");
        onToast(`${display} скопировано`);
      } else {
        onToast(`Не удалось скопировать. Сумма для перевода ${display}`);
      }
    } catch {
      onToast(`Не удалось скопировать. Сумма для перевода ${display}`);
    }
  }

  if (!tripDetail) {
    const lastClosedTrip = bootstrap.trips
      .filter((trip) => trip.status === "closed")
      .sort(
        (a, b) =>
          (b.end_at ?? b.start_at) - (a.end_at ?? a.start_at) ||
          b.id - a.id,
      )[0];

    return (
      <main class="screen">
        {!showGroupSwitcher && (
          <header class="screen-header">
            <div>
              <h1 class="page-title">{bootstrap.group.title}</h1>
              <p class="page-subtitle">Обзор поездок</p>
            </div>
          </header>
        )}

        <section class="card empty-state stack">
          <svg
            width="44"
            height="44"
            viewBox="0 0 24 24"
            fill="none"
            stroke="var(--accent)"
            stroke-width="1.6"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
            style={{ marginInline: "auto", opacity: 0.9 }}
          >
            <rect x="4" y="7" width="16" height="13" rx="2" />
            <path d="M9 7V5a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v2" />
            <path d="M4 12h16" />
          </svg>

          <h2 class="card-title">Активных поездок нет</h2>

          <p class="hint">
            {bootstrap.viewer.is_admin
              ? "Создайте новую поездку, чтобы начать учёт общих расходов."
              : "Попросите администратора группы создать поездку."}
          </p>

          <div class="stack-sm" style={{ width: "100%" }}>
            {bootstrap.viewer.is_admin && (
              <button
                type="button"
                class="btn btn-primary btn-block"
                disabled={busy}
                onClick={() => {
                  hapticImpact("medium");
                  props.onOpenCreateTrip();
                }}
              >
                + Создать поездку
              </button>
            )}

            {lastClosedTrip && (
              <button
                type="button"
                class="btn btn-secondary btn-block"
                disabled={busy}
                onClick={() => onNavigateTab("archive")}
              >
                Открыть архив
              </button>
            )}
          </div>
        </section>
      </main>
    );
  }

  const {
    members,
    expenses,
    transfers,
    viewer_is_active: active,
  } = tripDetail;

  const me = members.find(
    (member) => member.id === tripDetail.viewer_member_id,
  );

  const hasExpenses = expenses.length > 0;
  const reviewCount = expenses.reduce(
    (count, expense) => count + (expense.needs_review ? 1 : 0),
    0,
  );

  return (
    <main class="screen">
      <section class="hero-card">
        <div class="hero-header wrap">
          <h1 class="hero-title">{tripDetail.trip.name}</h1>

          <div class="hero-header-right">
            <button
              type="button"
              class={
                active
                  ? "hero-status-btn hero-status-active"
                  : "hero-status-btn"
              }
              aria-label="Перейти к параметрам поездки"
              disabled={busy}
              onClick={() => onNavigateTab("trip")}
            >
              <span>
                {active
                  ? "Участвую"
                  : me
                    ? "Участие завершено"
                    : "Не участвую"}
              </span>
              <svg
                width="14"
                height="14"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2.2"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="m9 18 6-6-6-6" />
              </svg>
            </button>
          </div>
        </div>

        <div>
          <div class="hero-label">Общий бюджет</div>

          <div class="total-amount">
            {formatRubles(tripDetail.total_kopecks)}
          </div>
        </div>

        {me && (
          <div class="hero-stats stats-grid">
            <div class="stat">
              <span class="stat-label">Мой баланс</span>

              <div class="stat-value">
                <Balance value={me.balance_kopecks} />
              </div>

              <span class="text-small hint">
                {roundKopecksToRubles(me.balance_kopecks) > 0
                  ? "Вам должны"
                  : roundKopecksToRubles(me.balance_kopecks) < 0
                    ? "Вы должны"
                    : "Всё рассчитано"}
              </span>
            </div>

            <div class="stat">
              <span class="stat-label">Моя доля</span>

              <span class="stat-value">
                {formatRubles(me.share_kopecks)}
              </span>

              <span class="text-small hint">
                Я заплатил {formatRubles(me.paid_kopecks)}
              </span>
            </div>
          </div>
        )}

        {!active ? (
          <div class="stack-sm">
            <button
              type="button"
              class="btn btn-primary btn-block"
              disabled={busy}
              onClick={() => {
                hapticImpact("medium");
                props.onOpenJoin();
              }}
            >
              {me ? "Вернуться в поездку" : "Присоединиться к поездке"}
            </button>

            {members.length > 0 && (
              <button
                type="button"
                class="btn btn-secondary btn-block"
                disabled={busy}
                onClick={props.onOpenAddExpense}
              >
                + Добавить трату
              </button>
            )}
          </div>
        ) : (
          members.length > 0 && (
            <button
              type="button"
              class="btn btn-primary btn-block"
              disabled={busy}
              onClick={props.onOpenAddExpense}
            >
              + Добавить трату
            </button>
          )
        )}
      </section>

      {reviewCount > 0 && (
        <button
          type="button"
          class="review-banner"
          disabled={busy}
          onClick={props.onOpenReviewExpenses}
        >
          <span class="review-banner-main">
            <svg
              width="17"
              height="17"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <circle cx="12" cy="12" r="9" />
              <path d="M9.5 9.5a2.5 2.5 0 0 1 4.8.9c0 1.6-2.3 2-2.3 3.3" />
              <path d="M12 17h.01" />
            </svg>
            <span>
              Требуют уточнения ·{" "}
              <span class="review-banner-count">{reviewCount}</span>
            </span>
          </span>

          <svg
            class="review-banner-arrow"
            width="17"
            height="17"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="m9 6 6 6-6 6" />
          </svg>
        </button>
      )}

      <section class="section">
        <div class="section-heading">
          <h2 class="section-title">Кто кому должен</h2>

          {transfers.length > 0 && (
            <span class="badge badge-muted">
              {transfers.length}
            </span>
          )}
        </div>

        {transfers.length > 0 ? (
          <div class="list">
            {transfers.map((transfer) => {
              const involvesMe =
                me !== undefined &&
                (transfer.from_member_id === me.id ||
                  transfer.to_member_id === me.id);

              const transferDisplay = formatTransferCopy(
                transfer.amount_kopecks,
              ).display;

              return (
                <button
                  type="button"
                  key={`${transfer.from_member_id}-${transfer.to_member_id}`}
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
                  onClick={() => {
                    void copyAmount(transfer.amount_kopecks);
                  }}
                >
                  <span class="transfer-names">
                    <span>{transfer.from_name}</span>

                    <span class="transfer-to">
                      <span
                        class="transfer-arrow"
                        aria-hidden="true"
                      >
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
                        <rect x="9" y="9" width="11" height="11" rx="2" />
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
            <p class="hint">
              {hasExpenses
                ? "Все рассчитались. Переводы не нужны."
                : "Пока нет трат."}
            </p>
          </div>
        )}
      </section>

      <section class="section">
        <div class="section-heading wrap">
          <h2 class="section-title">Балансы семей</h2>

          <button
            type="button"
            class="btn btn-link"
            disabled={busy}
            onClick={() => onNavigateTab("trip")}
          >
            О поездке
          </button>
        </div>

        {members.length > 0 ? (
          <div class="list">
            {members.map((member) => (
              <div class="row" key={member.id}>
                <div class="row-main">
                  <div class="row-title">
                    <span>{member.display_name}</span>
                    {member.id === me?.id && (
                      <span class="badge badge-info badge-xs">вы</span>
                    )}
                    <span class="member-count-text">
                      ·{" "}
                      {member.current_persons_x100 === null
                        ? "вышел"
                        : formatPersonsLabel(member.current_persons_x100)}
                    </span>
                  </div>

                  <div class="row-meta">
                    Доля {formatRubles(member.share_kopecks)}
                  </div>
                </div>

                <div class="row-right">
                  <Balance value={member.balance_kopecks} />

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
            <p class="hint">
              Пока никто не присоединился.
            </p>
          </div>
        )}
      </section>
    </main>
  );
}

import { useState } from "preact/hooks";

import {
  copyText,
  hapticImpact,
  hapticNotification,
  hapticSelection,
} from "../telegram";

import type {
  BootstrapResponse,
  CreateTripRequest,
  JoinTripRequest,
  TripDetailResponse,
} from "../types";

import {
  formatPersonsLabel,
  formatRubles,
  formatTransferCopy,
  parsePersonsX100,
  roundKopecksToRubles,
} from "../utils/money";

interface OverviewScreenProps {
  bootstrap: BootstrapResponse;
  tripDetail: TripDetailResponse | null;
  busy: boolean;
  onOpenAddExpense: () => void;
  onOpenSettings: () => void;
  onOpenReviewExpenses: () => void;
  onJoinTrip: (req: JoinTripRequest) => Promise<void>;
  onCreateTrip: (req: CreateTripRequest) => Promise<void>;
  onToast: (msg: string) => void;
  onNavigateTab: (
    tab: "overview" | "expenses" | "members" | "archive",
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
    busy,
    onToast,
    onNavigateTab,
  } = props;

  const [name, setName] = useState("");
  const [copyMembers, setCopyMembers] = useState(false);
  const [persons, setPersons] = useState("1");

  const [startMode, setStartMode] = useState<
    "now" | "trip_start"
  >("now");

  async function copyAmount(value: number): Promise<void> {
    const { clipboard, display } = formatTransferCopy(value);

    try {
      const copied = await copyText(clipboard);

      if (copied) {
        hapticNotification("success");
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
        <header class="screen-header">
          <div>
            <h1 class="page-title">{bootstrap.group.title}</h1>
            <p class="page-subtitle">Обзор поездок</p>
          </div>
        </header>

        <section class="card stack">
          <h2 class="card-title">Активных поездок нет</h2>

          {bootstrap.viewer.is_admin ? (
            <form
              class="stack"
              onSubmit={(event) => {
                event.preventDefault();

                if (busy || !name.trim()) {
                  return;
                }

                void props.onCreateTrip({
                  name: name.trim(),
                  timezone: bootstrap.group.default_timezone,
                  copy_from_trip_id:
                    copyMembers && lastClosedTrip
                      ? lastClosedTrip.id
                      : null,
                });
              }}
            >
              <label class="field">
                <span>Название поездки</span>

                <input
                  type="text"
                  required
                  value={name}
                  disabled={busy}
                  placeholder="Например, Байкал"
                  autoComplete="off"
                  onInput={(event) => {
                    setName(event.currentTarget.value);
                  }}
                />
              </label>

              <p class="field-help">
                Часовой пояс — {bootstrap.group.default_timezone}
              </p>

              {lastClosedTrip && (
                <label class="choice-row">
                  <input
                    type="checkbox"
                    checked={copyMembers}
                    disabled={busy}
                    onChange={(event) => {
                      hapticSelection();
                      setCopyMembers(event.currentTarget.checked);
                    }}
                  />

                  <span>
                    Скопировать участников из поездки
                    {" "}«{lastClosedTrip.name}»
                  </span>
                </label>
              )}

              <button
                type="submit"
                class="btn btn-primary btn-block"
                disabled={busy || !name.trim()}
                onClick={() => hapticImpact("light")}
              >
                {busy ? "Создаём…" : "Создать поездку"}
              </button>
            </form>
          ) : (
            <p class="hint">
              Попросите администратора группы создать поездку.
            </p>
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
  const parsedPersons = parsePersonsX100(persons);

  return (
    <main class="screen">
      <section class="hero-card">
        <div class="hero-header wrap">
          <h1 class="hero-title">{tripDetail.trip.name}</h1>

          <div class="hero-header-right">
            <span
              class={
                active
                  ? "hero-status hero-status-active"
                  : "hero-status"
              }
            >
              {active
                ? "Участвую"
                : me
                  ? "Участие завершено"
                  : "Не участвую"}
            </span>

            <button
              type="button"
              class="hero-settings-btn"
              aria-label="Настройки поездки"
              disabled={busy}
              onClick={props.onOpenSettings}
            >
              <svg
                width="18"
                height="18"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="1.9"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <circle cx="12" cy="12" r="3" />
                <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.01a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51h.01a1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.01a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z" />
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

        {members.length > 0 && (
          <button
            type="button"
            class="btn btn-primary btn-block"
            disabled={busy}
            onClick={props.onOpenAddExpense}
          >
            + Добавить трату
          </button>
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

      {!active && (
        <form
          class="card stack"
          onSubmit={(event) => {
            event.preventDefault();

            if (!parsedPersons.ok || busy) {
              return;
            }

            void props.onJoinTrip({
              persons_x100: parsedPersons.value,
              start_mode:
                (me?.periods.length ?? 0) > 0
                  ? "now"
                  : hasExpenses
                    ? startMode
                    : "trip_start",
            });
          }}
        >
          <h2 class="card-title">
            Присоединиться к поездке
          </h2>

          <label class="field">
            <span>Доля семьи</span>

            <input
              type="text"
              inputMode="decimal"
              required
              disabled={busy}
              value={persons}
              placeholder="1"
              autoComplete="off"
              aria-invalid={!parsedPersons.ok}
              aria-describedby="persons-help"
              onInput={(event) => {
                setPersons(event.currentTarget.value);
              }}
            />

            {parsedPersons.ok ? (
              <span class="field-help" id="persons-help">
                Например, 1 для одного человека или 2,5 для семьи.
              </span>
            ) : (
              <span
                class="field-error"
                id="persons-help"
                role="alert"
              >
                {parsedPersons.error}
              </span>
            )}
          </label>

          {(me?.periods.length ?? 0) > 0 ? (
            <p class="field-help">
              Повторное присоединение начнёт новый период участия с текущего
              момента. Прошлые траты останутся без изменений.
            </p>
          ) : hasExpenses ? (
            <fieldset disabled={busy}>
              <legend>Когда начать участие?</legend>

              <label class="choice-row">
                <input
                  type="radio"
                  name="participation-start"
                  value="trip_start"
                  checked={startMode === "trip_start"}
                  onChange={() => {
                    hapticSelection();
                    setStartMode("trip_start");
                  }}
                />

                <span>С начала поездки</span>
              </label>

              <label class="choice-row">
                <input
                  type="radio"
                  name="participation-start"
                  value="now"
                  checked={startMode === "now"}
                  onChange={() => {
                    hapticSelection();
                    setStartMode("now");
                  }}
                />

                <span>С текущего момента</span>
              </label>

              <p class="field-help">
                {startMode === "trip_start"
                  ? "Прошлые траты с автоматическим распределением пересчитаются."
                  : "Прошлые траты с автоматическим распределением останутся без изменений."}
              </p>
            </fieldset>
          ) : null}

          <button
            type="submit"
            class="btn btn-primary btn-block"
            disabled={busy || !parsedPersons.ok}
            onClick={() => hapticImpact("light")}
          >
            {busy ? "Подключаем…" : "Присоединиться"}
          </button>
        </form>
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
            onClick={() => onNavigateTab("members")}
          >
            Участники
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

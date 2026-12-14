import { useEffect, useRef, useState } from "preact/hooks";

import { ApiError, closeTrip, updateTrip } from "../api";
import { TimezoneField, validTimezone } from "../components/TimezoneField";
import { hapticImpact, hapticNotification } from "../telegram";
import type { TripDetailResponse, UpdateTripRequest } from "../types";
import { formatRubles } from "../utils/money";

export interface TripSettingsScreenProps {
  groupId: number;
  tripDetail: TripDetailResponse;
  onTripUpdated: (updated: TripDetailResponse, message: string) => void;
  onTripClosed: (closed: TripDetailResponse) => void;
  onReloadTrip: () => Promise<void>;
  onReviewExpenses: () => void;
  onClose: () => void;
  onBusyChange?: (busy: boolean) => void;
  onToast: (msg: string) => void;
}

const INACTIVITY_PRESETS = [0, 3, 5, 7] as const;

function formatReminderOption(days: number): string {
  if (days === 0) {
    return "Выкл";
  }
  const mod100 = days % 100;
  const mod10 = days % 10;
  if (mod100 >= 11 && mod100 <= 14) {
    return `${days} дней`;
  }
  if (mod10 === 1) {
    return `${days} день`;
  }
  if (mod10 >= 2 && mod10 <= 4) {
    return `${days} дня`;
  }
  return `${days} дней`;
}

type Action = "settings" | "close";

function describeError(reason: unknown): string {
  if (reason instanceof ApiError) {
    return reason.detail;
  }

  return reason instanceof Error
    ? reason.message
    : "Не удалось выполнить действие. Повторите попытку.";
}

export function TripSettingsScreen({
  groupId,
  tripDetail,
  onTripUpdated,
  onTripClosed,
  onReloadTrip,
  onReviewExpenses,
  onClose,
  onBusyChange,
  onToast,
}: TripSettingsScreenProps) {
  const { trip, expenses } = tripDetail;

  const [name, setName] = useState(trip.name);
  const [timezone, setTimezone] = useState(trip.timezone);
  const [inactivityDays, setInactivityDays] = useState(
    trip.inactivity_reminder_days,
  );
  const [confirmClose, setConfirmClose] = useState(false);
  const [busy, setBusy] = useState<Action | null>(null);
  const [error, setError] = useState<{ action: Action; message: string } | null>(null);

  const lock = useRef(false);
  const mounted = useRef(true);
  const busyCallback = useRef(onBusyChange);
  busyCallback.current = onBusyChange;
  const prevTripRef = useRef(trip);

  useEffect(() => {
    const prev = prevTripRef.current;
    if (prev !== trip) {
      if (name === prev.name) setName(trip.name);
      if (timezone === prev.timezone) setTimezone(trip.timezone);
      if (inactivityDays === prev.inactivity_reminder_days) {
        setInactivityDays(trip.inactivity_reminder_days);
      }
      prevTripRef.current = trip;
    }
  }, [trip, name, timezone, inactivityDays]);

  useEffect(() => {
    mounted.current = true;

    return () => {
      mounted.current = false;
      busyCallback.current?.(false);
    };
  }, []);

  useEffect(() => {
    busyCallback.current?.(busy !== null);
  }, [busy]);

  const validFields =
    name.trim().length > 0 &&
    name.trim().length <= 120 &&
    validTimezone(timezone) &&
    Number.isInteger(inactivityDays) &&
    inactivityDays >= 0 &&
    inactivityDays <= 365;

  const dirty =
    name.trim() !== trip.name ||
    timezone.trim() !== trip.timezone ||
    inactivityDays !== trip.inactivity_reminder_days;

  const reminderOptions = INACTIVITY_PRESETS.includes(
    trip.inactivity_reminder_days as (typeof INACTIVITY_PRESETS)[number],
  )
    ? [...INACTIVITY_PRESETS]
    : [...INACTIVITY_PRESETS, trip.inactivity_reminder_days].sort(
        (a, b) => a - b,
      );

  const reviewExpenses = expenses.filter((expense) => expense.needs_review);

  async function run(
    action: Action,
    request: () => Promise<TripDetailResponse>,
    success: (result: TripDetailResponse) => void,
  ): Promise<void> {
    if (lock.current) {
      return;
    }

    lock.current = true;
    setBusy(action);
    setError(null);

    let result: TripDetailResponse;

    try {
      result = await request();
    } catch (reason: unknown) {
      if (mounted.current) {
        const message = describeError(reason);
        setError({ action, message });
        hapticNotification("error");

        if (reason instanceof ApiError && reason.status === 0) {
          onToast("Связь прервалась. Проверьте данные перед повтором.");
        } else if (
          action === "close" &&
          reason instanceof ApiError &&
          reason.status === 409
        ) {
          setConfirmClose(false);
          void onReloadTrip();
        }
      }

      return;
    } finally {
      lock.current = false;

      if (mounted.current) {
        setBusy(null);
      }
    }

    if (mounted.current) {
      hapticNotification("success");
      success(result);
    }
  }

  return (
    <main class="screen">
      <header class="screen-header">
        <div>
          <h1 class="page-title">Настройки поездки</h1>
          <p class="page-subtitle">{trip.name}</p>
        </div>

        <button
          type="button"
          class="btn btn-secondary btn-sm"
          disabled={busy !== null}
          onClick={onClose}
        >
          Готово
        </button>
      </header>

      <div class="card stack">
        <form
          class="stack"
          onSubmit={(event) => {
            event.preventDefault();

            if (!validFields || !dirty) {
              return;
            }

            const patch: UpdateTripRequest = {};
            if (name.trim() !== trip.name) {
              patch.name = name.trim();
            }
            if (timezone.trim() !== trip.timezone) {
              patch.timezone = timezone.trim();
            }
            if (inactivityDays !== trip.inactivity_reminder_days) {
              patch.inactivity_reminder_days = inactivityDays;
            }

            void run(
              "settings",
              () => updateTrip(groupId, trip.id, patch),
              (updated) => {
                setName(updated.trip.name);
                setTimezone(updated.trip.timezone);
                setInactivityDays(updated.trip.inactivity_reminder_days);
                onTripUpdated(updated, "Настройки поездки сохранены.");
              },
            );
          }}
        >
          <fieldset class="stack" disabled={busy !== null}>
            <label class="field">
              <span>Название поездки</span>
              <input
                type="text"
                maxLength={120}
                placeholder="Например, Отпуск у моря"
                value={name}
                onInput={(event) => {
                  setName(event.currentTarget.value);
                  if (error?.action === "settings") setError(null);
                }}
              />
            </label>

            <TimezoneField
              value={timezone}
              onChange={(value) => {
                setTimezone(value);
                if (error?.action === "settings") setError(null);
              }}
            />

            {timezone.trim() !== trip.timezone && (
              <p class="alert-info">
                Даты и время будут отображаться в новом часовом поясе.
              </p>
            )}

            <div class="field inline-divider">
              <span class="field-label">Напомнить о простое</span>
              <div
                class="chips"
                role="group"
                aria-label="Напомнить о простое"
              >
                {reminderOptions.map((days) => (
                  <button
                    key={days}
                    type="button"
                    class="chip"
                    aria-pressed={inactivityDays === days}
                    onClick={() => {
                      hapticImpact();
                      setInactivityDays(days);
                      if (error?.action === "settings") setError(null);
                    }}
                  >
                    {formatReminderOption(days)}
                  </button>
                ))}
              </div>
              <span class="field-help">
                Один раз тихо напомнит в чат, если нет новых трат.
              </span>
            </div>

            {error?.action === "settings" && (
              <div class="alert-error" role="alert">
                {error.message}
              </div>
            )}

            <button
              type="submit"
              class="btn btn-primary btn-block"
              disabled={!validFields || !dirty}
            >
              {busy === "settings" ? "Сохранение…" : "Сохранить настройки"}
            </button>
          </fieldset>
        </form>
      </div>

      <section class="section">
        <div class="card card-danger stack-sm">
          <h2 class="card-title">Завершить поездку</h2>
          <p class="hint">
            Поездка перейдёт в архив, а добавление и изменение трат закроется.
          </p>

          {reviewExpenses.length > 0 && (
            <div class="alert-warn stack-sm" role="status">
              <strong>
                Трат с пометкой «Уточнить»: {reviewExpenses.length}
              </strong>
              <ul class="review-summary-list">
                {reviewExpenses.slice(0, 5).map((expense) => (
                  <li class="review-summary-item" key={expense.id}>
                    <span>{expense.description}</span>
                    <strong>{formatRubles(expense.amount_kopecks)}</strong>
                  </li>
                ))}
                {reviewExpenses.length > 5 && (
                  <li class="review-summary-more">
                    …и ещё {reviewExpenses.length - 5}
                  </li>
                )}
              </ul>
              <button
                type="button"
                class="btn btn-warn-soft btn-sm btn-block"
                disabled={busy !== null}
                onClick={onReviewExpenses}
              >
                Разобрать траты
              </button>
            </div>
          )}

          {confirmClose ? (
            <div class="alert-warn stack-sm">
              <strong>
                {reviewExpenses.length > 0
                  ? `Всё равно завершить поездку «${trip.name}»?`
                  : `Завершить поездку «${trip.name}»?`}
              </strong>
              <div class="button-row">
                <button
                  type="button"
                  class="btn btn-secondary"
                  disabled={busy !== null}
                  onClick={() => setConfirmClose(false)}
                >
                  Отмена
                </button>
                <button
                  type="button"
                  class="btn btn-danger"
                  disabled={busy !== null}
                  onClick={() =>
                    void run(
                      "close",
                      () =>
                        closeTrip(groupId, trip.id, {
                          force: reviewExpenses.length > 0,
                        }),
                      onTripClosed,
                    )
                  }
                >
                  {reviewExpenses.length > 0
                    ? "Всё равно завершить"
                    : "Да, завершить"}
                </button>
              </div>
            </div>
          ) : (
            <button
              type="button"
              class="btn btn-danger-light btn-block"
              disabled={busy !== null}
              onClick={() => {
                if (error?.action === "close") setError(null);
                setConfirmClose(true);
                hapticImpact("medium");
              }}
            >
              {busy === "close" ? "Завершение…" : "Завершить поездку"}
            </button>
          )}

          {error?.action === "close" && (
            <div class="alert-error" role="alert">
              {error.message}
            </div>
          )}
        </div>
      </section>
    </main>
  );
}

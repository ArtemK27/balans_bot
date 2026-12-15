import { useEffect, useRef, useState } from "preact/hooks";

import { ApiError, closeTrip, leaveTrip, updateTrip } from "../api";
import { TimezoneField, validTimezone } from "../components/TimezoneField";
import {
  hapticImpact,
  hapticNotification,
  hapticSelection,
} from "../telegram";
import type { TripDetailResponse, UpdateTripRequest } from "../types";
import {
  formatPersonsLabel,
  formatRubles,
  formatTimestamp,
} from "../utils/money";

export interface TripSettingsScreenProps {
  groupId: number;
  tripDetail: TripDetailResponse;
  isAdmin: boolean;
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

type Action = "settings" | "close" | "leave" | "reload";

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
  isAdmin,
  onTripUpdated,
  onTripClosed,
  onReloadTrip,
  onReviewExpenses,
  onClose,
  onBusyChange,
  onToast,
}: TripSettingsScreenProps) {
  const { trip, expenses, members, viewer_member_id, viewer_is_active } = tripDetail;
  const me = members.find((member) => member.id === viewer_member_id);

  const [name, setName] = useState(trip.name);
  const [timezone, setTimezone] = useState(trip.timezone);
  const [inactivityDays, setInactivityDays] = useState(
    trip.inactivity_reminder_days,
  );
  const [confirmClose, setConfirmClose] = useState(false);
  const [confirmLeave, setConfirmLeave] = useState(false);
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

  async function handleReload(): Promise<void> {
    if (lock.current) {
      return;
    }

    hapticImpact("light");
    lock.current = true;
    setBusy("reload");
    setError(null);

    try {
      await onReloadTrip();
    } finally {
      lock.current = false;
      if (mounted.current) {
        setBusy(null);
      }
    }
  }

  return (
    <main class="screen">
      <header class="screen-header">
        <div>
          <h1 class="page-title">
            {isAdmin ? "Настройки поездки" : "Поездка"}
          </h1>
          <p class="page-subtitle">{trip.name}</p>
        </div>

        <button
          type="button"
          class="btn btn-secondary btn-sm"
          disabled={busy !== null}
          onClick={() => {
            hapticImpact("light");
            onClose();
          }}
        >
          Готово
        </button>
      </header>

      {isAdmin ? (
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
                        hapticSelection();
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
                onClick={() => hapticImpact("light")}
              >
                {busy === "settings" ? "Сохранение…" : "Сохранить настройки"}
              </button>
            </fieldset>
          </form>
        </div>
      ) : (
        <section class="card stack">
          <div class="settings-info-list">
            <div class="settings-info-row">
              <span class="hint">Статус участия</span>
              <strong>
                {viewer_is_active
                  ? me?.current_persons_x100 != null
                    ? `Участвую · ${formatPersonsLabel(me.current_persons_x100)}`
                    : "Участвую"
                  : me
                    ? "Участие завершено"
                    : "Не участвую"}
              </strong>
            </div>
            <div class="settings-info-row">
              <span class="hint">Начало поездки</span>
              <span>{formatTimestamp(trip.start_at, trip.timezone)}</span>
            </div>
            <div class="settings-info-row">
              <span class="hint">Часовой пояс</span>
              <span>{trip.timezone}</span>
            </div>
            <div class="settings-info-row">
              <span class="hint">Напоминание о простое</span>
              <span>{formatReminderOption(trip.inactivity_reminder_days)}</span>
            </div>
          </div>

          <div class="stack-sm">
            <button
              type="button"
              class="btn btn-secondary btn-block"
              disabled={busy !== null}
              onClick={() => void handleReload()}
            >
              {busy === "reload" ? "Обновляем…" : "Обновить данные"}
            </button>

            {reviewExpenses.length > 0 && (
              <button
                type="button"
                class="btn btn-warn-soft btn-block"
                disabled={busy !== null}
                onClick={onReviewExpenses}
              >
                Разобрать траты с пометкой «Уточнить» ({reviewExpenses.length})
              </button>
            )}
          </div>
        </section>
      )}

      {viewer_is_active && (
        <section class="section">
          <div class="card stack-sm">
            <h2 class="card-title">Участие в поездке</h2>
            <p class="hint">
              Если вы уезжаете раньше, выйдите из поездки — новые общие траты
              не будут на вас начисляться, а история расчётов сохранится.
            </p>

            {confirmLeave ? (
              <div class="alert-warn stack-sm">
                <strong>Выйти из поездки «{trip.name}»?</strong>
                <p>
                  Новые общие траты не будут начисляться на вашу семью. Вы
                  сможете присоединиться снова в любой момент.
                </p>
                <div class="button-row">
                  <button
                    type="button"
                    class="btn btn-secondary"
                    disabled={busy !== null}
                    onClick={() => {
                      hapticSelection();
                      setConfirmLeave(false);
                    }}
                  >
                    Остаться
                  </button>
                  <button
                    type="button"
                    class="btn btn-danger"
                    disabled={busy !== null}
                    onClick={() =>
                      void run(
                        "leave",
                        () => leaveTrip(groupId, trip.id),
                        (updated) => {
                          onTripUpdated(updated, "Вы вышли из поездки.");
                          onClose();
                        },
                      )
                    }
                  >
                    {busy === "leave" ? "Выход…" : "Да, выйти"}
                  </button>
                </div>
              </div>
            ) : (
              <button
                type="button"
                class="btn btn-danger-light btn-block"
                disabled={busy !== null}
                onClick={() => {
                  if (error?.action === "leave") setError(null);
                  setConfirmLeave(true);
                  hapticImpact("medium");
                }}
              >
                Выйти из поездки
              </button>
            )}

            {error?.action === "leave" && (
              <div class="alert-error" role="alert">
                {error.message}
              </div>
            )}
          </div>
        </section>
      )}

      {isAdmin && (
        <section class="section">
          <div class="card stack-sm">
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
                    onClick={() => {
                      hapticSelection();
                      setConfirmClose(false);
                    }}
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
      )}
    </main>
  );
}

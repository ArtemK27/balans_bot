import { useEffect, useRef, useState } from "preact/hooks";

import { ApiError, closeTrip, updateTrip } from "../api";
import { TimezoneField, validTimezone } from "../components/TimezoneField";
import { hapticImpact, hapticNotification } from "../telegram";
import type { TripDetailResponse } from "../types";

export interface TripSettingsScreenProps {
  groupId: number;
  tripDetail: TripDetailResponse;
  onTripUpdated: (updated: TripDetailResponse, message: string) => void;
  onTripClosed: (closed: TripDetailResponse) => void;
  onClose: () => void;
  onBusyChange?: (busy: boolean) => void;
  onToast: (msg: string) => void;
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
  onClose,
  onBusyChange,
  onToast,
}: TripSettingsScreenProps) {
  const { trip } = tripDetail;

  const [name, setName] = useState(trip.name);
  const [timezone, setTimezone] = useState(trip.timezone);
  const [confirmClose, setConfirmClose] = useState(false);
  const [busy, setBusy] = useState<Action | null>(null);
  const [error, setError] = useState<{ action: Action; message: string } | null>(null);

  const lock = useRef(false);
  const mounted = useRef(true);
  const busyCallback = useRef(onBusyChange);
  busyCallback.current = onBusyChange;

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
    validTimezone(timezone);

  const dirty =
    name.trim() !== trip.name || timezone.trim() !== trip.timezone;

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

            void run(
              "settings",
              () =>
                updateTrip(groupId, trip.id, {
                  name: name.trim(),
                  timezone: timezone.trim(),
                }),
              (updated) => {
                setName(updated.trip.name);
                setTimezone(updated.trip.timezone);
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

          {confirmClose ? (
            <div class="alert-warn stack-sm">
              <strong>Завершить поездку «{trip.name}»?</strong>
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
                      () => closeTrip(groupId, trip.id),
                      onTripClosed,
                    )
                  }
                >
                  Да, завершить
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

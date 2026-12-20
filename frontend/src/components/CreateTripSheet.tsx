import { useEffect, useRef, useState } from "preact/hooks";

import { ApiError } from "../api";
import { hapticImpact, hapticNotification } from "../telegram";
import type { CreateTripRequest, TripSummaryDTO } from "../types";
import { formatTimestamp } from "../utils/money";
import { BottomSheet } from "./BottomSheet";

export interface CreateTripSheetProps {
  defaultTimezone: string;
  closedTrips: TripSummaryDTO[];
  busy: boolean;
  onSubmit: (req: CreateTripRequest) => Promise<void>;
  onClose: () => void;
}

export function CreateTripSheet({
  defaultTimezone,
  closedTrips,
  busy,
  onSubmit,
  onClose,
}: CreateTripSheetProps) {
  const [name, setName] = useState("");
  const [copyFamilies, setCopyFamilies] = useState(false);
  const [copyId, setCopyId] = useState<number | null>(
    closedTrips[0]?.id ?? null,
  );
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const nameInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      nameInputRef.current?.focus();
    }, 60);
    return () => window.clearTimeout(timer);
  }, []);

  useEffect(() => {
    if (copyId !== null && closedTrips.some((trip) => trip.id === copyId)) {
      return;
    }
    setCopyId(closedTrips[0]?.id ?? null);
  }, [closedTrips, copyId]);

  const isBusy = busy || submitting;
  const trimmedName = name.trim();
  const canSubmit =
    trimmedName.length > 0 &&
    trimmedName.length <= 120 &&
    (!copyFamilies || copyId !== null);

  async function handleSubmit(event: Event): Promise<void> {
    event.preventDefault();

    if (!canSubmit || isBusy) {
      return;
    }

    setSubmitting(true);
    setError("");
    hapticImpact("medium");

    try {
      await onSubmit({
        name: trimmedName,
        timezone: defaultTimezone || "Asia/Vladivostok",
        copy_from_trip_id: copyFamilies ? copyId : null,
      });
      hapticNotification("success");
      onClose();
    } catch (cause: unknown) {
      hapticNotification("error");
      if (cause instanceof ApiError) {
        setError(cause.detail);
      } else if (cause instanceof Error) {
        setError(cause.message);
      } else {
        setError("Не удалось создать поездку. Попробуйте ещё раз.");
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <BottomSheet
      title="Новая поездка"
      busy={isBusy}
      onClose={onClose}
    >
      <form class="stack" onSubmit={(event) => void handleSubmit(event)}>
        <fieldset class="stack" disabled={isBusy}>
          <label class="field">
            <span>Название поездки</span>
            <input
              ref={nameInputRef}
              type="text"
              required
              maxLength={120}
              placeholder="Например, Байкал"
              autoComplete="off"
              value={name}
              onInput={(event) => {
                setName(event.currentTarget.value);
                if (error) setError("");
              }}
            />
          </label>

          {closedTrips.length > 0 && (
            <>
              <label class="choice-row">
                <input
                  type="checkbox"
                  checked={copyFamilies}
                  onChange={(event) => {
                    hapticImpact("light");
                    setCopyFamilies(event.currentTarget.checked);
                    if (error) setError("");
                  }}
                />
                <span>
                  {closedTrips.length === 1
                    ? `Скопировать семьи из поездки «${closedTrips[0].name}»`
                    : "Скопировать семьи из прошлой поездки"}
                </span>
              </label>

              {copyFamilies && closedTrips.length > 1 && (
                <label class="field">
                  <span>Из какой поездки</span>
                  <select
                    value={copyId === null ? "" : String(copyId)}
                    onChange={(event) =>
                      setCopyId(Number(event.currentTarget.value))
                    }
                  >
                    {closedTrips.map((trip) => (
                      <option key={trip.id} value={trip.id}>
                        {trip.name} · {formatTimestamp(trip.start_at, trip.timezone)}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </>
          )}

          {error && (
            <div class="alert-error" role="alert">
              {error}
            </div>
          )}

          <button
            type="submit"
            class="btn btn-primary btn-block"
            disabled={!canSubmit || isBusy}
          >
            {isBusy ? "Создаём…" : "Создать поездку"}
          </button>
        </fieldset>
      </form>
    </BottomSheet>
  );
}

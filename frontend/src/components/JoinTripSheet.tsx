import { useState } from "preact/hooks";

import { ApiError } from "../api";
import { hapticImpact, hapticNotification } from "../telegram";
import type { JoinTripRequest } from "../types";
import { parsePersonsX100 } from "../utils/money";
import { BottomSheet } from "./BottomSheet";

export interface JoinTripSheetProps {
  tripName: string;
  hasExpenses: boolean;
  hasPriorPeriods: boolean;
  defaultDisplayName?: string;
  busy: boolean;
  onSubmit: (req: JoinTripRequest) => Promise<void>;
  onClose: () => void;
}

export function JoinTripSheet({
  tripName,
  hasExpenses,
  hasPriorPeriods,
  defaultDisplayName,
  busy,
  onSubmit,
  onClose,
}: JoinTripSheetProps) {
  const [persons, setPersons] = useState("1");
  const [startMode, setStartMode] = useState<"now" | "trip_start">("now");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const parsed = parsePersonsX100(persons);
  const isBusy = busy || submitting;

  async function handleSubmit(event: Event): Promise<void> {
    event.preventDefault();

    if (!parsed.ok || isBusy) {
      return;
    }

    setSubmitting(true);
    setError("");
    hapticImpact("medium");

    try {
      await onSubmit({
        persons_x100: parsed.value,
        start_mode: hasPriorPeriods
          ? "now"
          : hasExpenses
            ? startMode
            : "trip_start",
        ...(defaultDisplayName ? { display_name: defaultDisplayName } : {}),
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
        setError("Не удалось присоединиться. Попробуйте ещё раз.");
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <BottomSheet
      title={hasPriorPeriods ? "Вернуться в поездку" : "Присоединиться"}
      subtitle={tripName}
      busy={isBusy}
      onClose={onClose}
    >
      <form class="stack" onSubmit={(event) => void handleSubmit(event)}>
        <fieldset class="stack" disabled={isBusy}>
          <label class="field">
            <span>Размер вашей семьи</span>
            <input
              type="text"
              inputMode="decimal"
              required
              autoComplete="off"
              maxLength={32}
              placeholder="1"
              value={persons}
              aria-invalid={!parsed.ok}
              aria-describedby="join-persons-help"
              onInput={(event) => {
                setPersons(event.currentTarget.value);
                if (error) setError("");
              }}
            />

            {parsed.ok ? (
              <span class="field-help" id="join-persons-help">
                Например, 1 или 2,5 для семьи.
              </span>
            ) : (
              <span class="field-error" id="join-persons-help" role="alert">
                {parsed.error}
              </span>
            )}
          </label>

          {hasPriorPeriods ? (
            <p class="field-help">
              Новый период начнётся с текущего момента. Прошлые траты останутся
              без изменений.
            </p>
          ) : hasExpenses ? (
            <div class="stack-sm">
              <span class="field-label">Когда начать участие</span>
              <div class="segmented" role="group" aria-label="Начало участия">
                <button
                  type="button"
                  aria-pressed={startMode === "now"}
                  onClick={() => {
                    hapticImpact("light");
                    setStartMode("now");
                  }}
                >
                  С текущего момента
                </button>
                <button
                  type="button"
                  aria-pressed={startMode === "trip_start"}
                  onClick={() => {
                    hapticImpact("light");
                    setStartMode("trip_start");
                  }}
                >
                  С начала поездки
                </button>
              </div>
              <p class="field-help">
                {startMode === "now"
                  ? "Предыдущие общие траты останутся без изменений."
                  : "Предыдущие общие траты будут пересчитаны с учётом вашей семьи."}
              </p>
            </div>
          ) : (
            <p class="field-help">Участие начнётся с начала поездки.</p>
          )}

          {error && (
            <div class="alert-error" role="alert">
              {error}
            </div>
          )}

          <button
            type="submit"
            class="btn btn-primary btn-block"
            disabled={!parsed.ok || isBusy}
          >
            {isBusy
              ? "Подключаем…"
              : hasPriorPeriods
                ? "Вернуться в поездку"
                : "Присоединиться"}
          </button>
        </fieldset>
      </form>
    </BottomSheet>
  );
}

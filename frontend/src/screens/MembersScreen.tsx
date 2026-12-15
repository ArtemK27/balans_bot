import { useEffect, useRef, useState } from "preact/hooks";

import {
  ApiError,
  createTrip,
  joinTrip,
  updateMember,
} from "../api";
import { TimezoneField, validTimezone } from "../components/TimezoneField";
import { hapticImpact, hapticNotification } from "../telegram";
import type {
  BootstrapResponse,
  MemberDTO,
  PeriodDTO,
  PeriodInputDTO,
  TripDetailResponse,
  UpdateMemberRequest,
} from "../types";
import {
  dateTimeLocalToTimestamp,
  formatPersons,
  formatPersonsLabel,
  formatTimestamp,
  generateUuid,
  parsePersonsX100,
  timestampToDateTimeLocal,
} from "../utils/money";

export interface MembersScreenProps {
  bootstrap: BootstrapResponse;
  tripDetail: TripDetailResponse | null;
  onTripUpdated: (updated: TripDetailResponse, message: string) => void;
  onTripCreated: (created: TripDetailResponse) => void;
  onReloadTrip?: () => Promise<void>;
  onToast: (msg: string) => void;
}

interface PeriodDraft {
  key: string;
  persons: string;
  start: string;
  end: string;
  original: PeriodDTO | null;
}

interface MemberDraft {
  memberId: number;
  name: string;
  timezone: string;
  periodsVersion: number;
  quickPersons: string;
  initialQuickPersons: string;
  quickApplyMode: "from_now" | "all_time";
  hasActivePeriod: boolean;
  advancedPeriods: boolean;
  periodsTouched: boolean;
  periods: PeriodDraft[];
}

type Action =
  | "create"
  | "join"
  | "member";

function createPeriodDraft(
  period: PeriodDTO,
  timezone: string,
): PeriodDraft {
  return {
    key: `period-${period.id}`,
    persons: formatPersons(period.persons_x100),
    start: timestampToDateTimeLocal(period.start_at, timezone),
    end: period.end_at === null
      ? ""
      : timestampToDateTimeLocal(period.end_at, timezone),
    original: period,
  };
}

function resolvePeriodTime(
  value: string,
  original: number | null,
  timezone: string,
): number | null {
  if (original !== null && timestampToDateTimeLocal(original, timezone) === value) {
    return original;
  }

  return dateTimeLocalToTimestamp(value, timezone);
}

function parsePeriods(draft: MemberDraft): PeriodInputDTO[] {
  const periods = draft.periods.map((period, index): PeriodInputDTO => {
    const label = `Период ${index + 1}`;
    const persons = parsePersonsX100(period.persons);

    if (!persons.ok) {
      throw new Error(`${label}. ${persons.error}`);
    }

    const start = resolvePeriodTime(
      period.start,
      period.original?.start_at ?? null,
      draft.timezone,
    );

    const end = period.end
      ? resolvePeriodTime(
          period.end,
          period.original?.end_at ?? null,
          draft.timezone,
        )
      : null;

    if (start === null) {
      throw new Error(`${label}. Проверьте дату и время начала.`);
    }

    if (period.end && end === null) {
      throw new Error(`${label}. Проверьте дату и время окончания.`);
    }

    if (end !== null && end <= start) {
      throw new Error(`${label}. Окончание должно быть позже начала.`);
    }

    return {
      persons_x100: persons.value,
      start_at: start,
      end_at: end,
    };
  });

  periods.sort((a, b) => a.start_at - b.start_at);

  for (let index = 1; index < periods.length; index += 1) {
    const previous = periods[index - 1];
    const current = periods[index];

    if (previous.end_at == null || previous.end_at > current.start_at) {
      throw new Error(
        "Периоды пересекаются. Завершите предыдущий период до начала следующего.",
      );
    }
  }

  return periods;
}

function periodsChanged(
  original: PeriodDTO[],
  next: PeriodInputDTO[],
): boolean {
  if (original.length !== next.length) {
    return true;
  }

  const sorted = [...original].sort((a, b) => a.start_at - b.start_at);

  return sorted.some((period, index) => {
    const updated = next[index];

    return (
      period.persons_x100 !== updated.persons_x100 ||
      period.start_at !== updated.start_at ||
      period.end_at !== updated.end_at
    );
  });
}

function describeError(reason: unknown, action: Action): string {
  if (reason instanceof ApiError) {
    if (reason.status === 422 && action === "member") {
      if (/без активных участников|без участников|by_family_auto/i.test(reason.detail)) {
        return `Нельзя сохранить периоды. Общая трата останется без активных семей. Проверьте даты участия. ${reason.detail}`;
      }

      return `Проверьте имя и периоды участия. ${reason.detail}`;
    }

    return reason.detail;
  }

  return reason instanceof Error
    ? reason.message
    : "Не удалось выполнить действие. Повторите попытку.";
}

export function MembersScreen(props: MembersScreenProps) {
  const activeId = props.tripDetail?.trip.status === "active"
    ? props.tripDetail.trip.id
    : "new";

  return (
    <MembersContent
      key={`${props.bootstrap.group.id}:${activeId}`}
      {...props}
    />
  );
}

function MembersContent(props: MembersScreenProps) {
  const {
    bootstrap,
    tripDetail,
    onTripUpdated,
    onTripCreated,
    onToast,
  } = props;

  const detail = tripDetail?.trip.status === "active" ? tripDetail : null;
  const groupId = bootstrap.group.id;
  const admin = bootstrap.viewer.is_admin;
  const closedTrips = bootstrap.trips
    .filter((trip) => trip.status === "closed")
    .sort((a, b) => (b.end_at ?? b.start_at) - (a.end_at ?? a.start_at));

  const viewer = detail?.members.find(
    (member) => member.id === detail.viewer_member_id,
  );

  const hasPriorPeriods = (viewer?.periods.length ?? 0) > 0;

  const [name, setName] = useState(detail?.trip.name ?? "");
  const [timezone, setTimezone] = useState(
    detail?.trip.timezone || bootstrap.group.default_timezone || "Europe/Moscow",
  );
  const [copyFamilies, setCopyFamilies] = useState(false);
  const [copyId, setCopyId] = useState<number | null>(
    closedTrips[0]?.id ?? null,
  );
  const [persons, setPersons] = useState("1");
  const [startMode, setStartMode] = useState<"trip_start" | "now">(
    hasPriorPeriods ? "now" : "trip_start",
  );
  const [editor, setEditor] = useState<MemberDraft | null>(null);
  const [openPeriods, setOpenPeriods] = useState<Record<number, boolean>>({});
  const [busy, setBusy] = useState<Action | null>(null);
  const [error, setError] = useState<{
    action: Action;
    message: string;
  } | null>(null);

  const lock = useRef(false);
  const mounted = useRef(true);
  const previousTrip = useRef(detail?.trip);

  useEffect(() => {
    mounted.current = true;

    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    const previous = previousTrip.current;
    const current = detail?.trip;

    if (previous && current) {
      if (name === previous.name && current.name !== previous.name) {
        setName(current.name);
      }

      if (
        timezone === previous.timezone &&
        current.timezone !== previous.timezone
      ) {
        setTimezone(current.timezone);
      }
    }

    previousTrip.current = current;
  }, [detail?.trip, name, timezone]);

  useEffect(() => {
    if (copyId !== null && closedTrips.some((trip) => trip.id === copyId)) {
      return;
    }

    setCopyId(closedTrips[0]?.id ?? null);
  }, [bootstrap.trips, copyId]);

  function clearError(action: Action): void {
    setError((current) => current?.action === action ? null : current);
  }

  function renderError(action: Action) {
    return error?.action === action ? (
      <div class="alert-error" role="alert">
        {error.message}
      </div>
    ) : null;
  }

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
        const message = describeError(reason, action);

        setError({ action, message });
        hapticNotification("error");

        if (reason instanceof ApiError && reason.status === 0) {
          onToast("Связь прервалась. Проверьте данные перед повтором.");
        } else if (
          action === "member" &&
          reason instanceof ApiError &&
          reason.status === 409
        ) {
          setEditor(null);
          onToast(message);
          void props.onReloadTrip?.();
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

  function openEditor(member: MemberDTO): void {
    if (!detail || busy || !admin) {
      return;
    }

    setError(null);

    const initialQuick =
      member.is_active && member.current_persons_x100 !== null
        ? formatPersons(member.current_persons_x100)
        : "";

    setEditor({
      memberId: member.id,
      name: member.display_name,
      timezone: detail.trip.timezone,
      periodsVersion: member.periods_version,
      quickPersons: initialQuick,
      initialQuickPersons: initialQuick,
      quickApplyMode: "from_now",
      hasActivePeriod: member.is_active,
      advancedPeriods: false,
      periodsTouched: false,
      periods: [...member.periods]
        .sort((a, b) => a.start_at - b.start_at)
        .map((period) => createPeriodDraft(period, detail.trip.timezone)),
    });

    hapticImpact();
  }

  function stepQuickPersons(delta: number): void {
    if (!editor) {
      return;
    }

    const parsed = parsePersonsX100(editor.quickPersons);
    const base = parsed.ok ? parsed.value : delta > 0 ? 0 : 100;
    const next = Math.max(100, Math.min(10_000, base + delta * 100));

    clearError("member");
    hapticImpact();
    setEditor({
      ...editor,
      quickPersons: formatPersons(next),
    });
  }

  function changePeriod(key: string, patch: Partial<PeriodDraft>): void {
    clearError("member");

    setEditor((current) => current && ({
      ...current,
      periodsTouched: true,
      periods: current.periods.map((period) =>
        period.key === key ? { ...period, ...patch } : period,
      ),
    }));
  }

  function addPeriod(): void {
    if (!editor || !detail) {
      return;
    }

    const last = editor.periods[editor.periods.length - 1];

    const start = last?.end ||
      timestampToDateTimeLocal(
        editor.periods.length === 0
          ? detail.trip.start_at
          : Math.floor(Date.now() / 1000),
        editor.timezone,
      );

    const period: PeriodDraft = {
      key: generateUuid(),
      persons: last?.persons ?? "1",
      start,
      end: "",
      original: null,
    };

    clearError("member");
    setEditor({
      ...editor,
      periodsTouched: true,
      periods: [...editor.periods, period],
    });
  }

  function removePeriod(key: string): void {
    clearError("member");

    setEditor((current) => current && ({
      ...current,
      periodsTouched: true,
      periods: current.periods.filter((period) => period.key !== key),
    }));
  }

  function buildQuickPeriods(
    member: MemberDTO,
    draft: MemberDraft,
    tripStartAt: number,
  ): PeriodInputDTO[] {
    const parsed = parsePersonsX100(draft.quickPersons);

    if (!parsed.ok) {
      throw new Error(parsed.error);
    }

    const now = Math.floor(Date.now() / 1000);
    const sorted = [...member.periods].sort((a, b) => a.start_at - b.start_at);
    const activeIndex = sorted.findIndex(
      (period) =>
        period.start_at <= now &&
        (period.end_at === null || now < period.end_at),
    );

    const next: PeriodInputDTO[] = sorted.map((period) => ({
      persons_x100: period.persons_x100,
      start_at: period.start_at,
      end_at: period.end_at,
    }));

    if (activeIndex !== -1) {
      const active = next[activeIndex];

      if (draft.quickApplyMode === "all_time" || now <= active.start_at) {
        next[activeIndex] = {
          ...active,
          persons_x100: parsed.value,
        };
      } else {
        next.splice(
          activeIndex,
          1,
          {
            persons_x100: active.persons_x100,
            start_at: active.start_at,
            end_at: now,
          },
          {
            persons_x100: parsed.value,
            start_at: now,
            end_at: active.end_at,
          },
        );
      }

      return next;
    }

    const pastEnd = sorted.reduce<number | null>(
      (max, period) =>
        period.start_at <= now && period.end_at !== null
          ? max === null
            ? period.end_at
            : Math.max(max, period.end_at)
          : max,
      null,
    );

    const nextFutureStart = sorted.reduce<number | null>(
      (min, period) =>
        period.start_at > now
          ? min === null
            ? period.start_at
            : Math.min(min, period.start_at)
          : min,
      null,
    );

    const startAt = Math.max(now, pastEnd ?? tripStartAt);
    const endAt =
      nextFutureStart !== null && startAt < nextFutureStart
        ? nextFutureStart
        : null;

    if (nextFutureStart !== null && startAt >= nextFutureStart) {
      throw new Error(
        "У семьи уже задан будущий период участия. Измените даты в разделе «Даты и периоды».",
      );
    }

    next.push({
      persons_x100: parsed.value,
      start_at: startAt,
      end_at: endAt,
    });
    next.sort((a, b) => a.start_at - b.start_at);

    return next;
  }

  function toggleAdvancedPeriods(member: MemberDTO): void {
    if (!editor || !detail) {
      return;
    }

    const opening = !editor.advancedPeriods;

    if (
      opening &&
      !editor.periodsTouched &&
      editor.quickPersons.trim() !== editor.initialQuickPersons.trim()
    ) {
      const parsed = parsePersonsX100(editor.quickPersons);

      if (parsed.ok) {
        try {
          const synced = buildQuickPeriods(member, editor, detail.trip.start_at);
          setEditor({
            ...editor,
            advancedPeriods: true,
            periodsTouched: true,
            periods: synced.map((period) => ({
              key: generateUuid(),
              persons: formatPersons(period.persons_x100),
              start: timestampToDateTimeLocal(period.start_at, editor.timezone),
              end:
                period.end_at == null
                  ? ""
                  : timestampToDateTimeLocal(period.end_at, editor.timezone),
              original: null,
            })),
          });
          return;
        } catch {
          // Если быстрое слияние не применимо, просто раскрываем текущие периоды.
        }
      }
    }

    hapticImpact("light");
    setEditor({
      ...editor,
      advancedPeriods: opening,
    });
  }

  function saveMember(member: MemberDTO): void {
    if (!detail || !editor || !admin || editor.memberId !== member.id) {
      return;
    }

    const draft = editor;
    const trip = detail.trip;

    hapticImpact("medium");
    void run(
      "member",
      async () => {
        if (draft.timezone !== trip.timezone) {
          throw new Error(
            "Часовой пояс поездки изменился. Откройте редактор семьи заново.",
          );
        }

        const displayName = draft.name.trim();

        if (!displayName || displayName.length > 80) {
          throw new Error("Введите имя семьи длиной от 1 до 80 символов.");
        }

        const payload: UpdateMemberRequest = {};

        if (displayName !== member.display_name) {
          payload.display_name = displayName;
        }

        const quickChanged =
          !draft.periodsTouched &&
          draft.quickPersons.trim() !== draft.initialQuickPersons.trim();

        if (draft.periodsTouched) {
          const periods = parsePeriods(draft);

          if (periodsChanged(member.periods, periods)) {
            payload.periods = periods;
            payload.expected_periods_version = draft.periodsVersion;
          }
        } else if (quickChanged) {
          const periods = buildQuickPeriods(member, draft, trip.start_at);

          if (periodsChanged(member.periods, periods)) {
            payload.periods = periods;
            payload.expected_periods_version = draft.periodsVersion;
          }
        }

        if (payload.display_name === undefined && payload.periods === undefined) {
          throw new Error("Нет изменений для сохранения.");
        }

        return updateMember(groupId, trip.id, member.id, payload);
      },
      (updated) => {
        setEditor(null);
        onTripUpdated(updated, "Данные семьи сохранены.");
      },
    );
  }

  const validTripFields =
    name.trim().length > 0 &&
    name.trim().length <= 120 &&
    validTimezone(timezone);

  const tripFields = (
    <>
      <label class="field">
        <span>Название поездки</span>
        <input
          type="text"
          maxLength={120}
          placeholder="Например, Отпуск у моря"
          value={name}
          onInput={(event) => {
            setName(event.currentTarget.value);
            clearError("create");
          }}
        />
      </label>

      <TimezoneField
        value={timezone}
        onChange={(value) => {
          setTimezone(value);
          clearError("create");
        }}
      />
    </>
  );

  if (!detail) {
    if (bootstrap.active_trip_id !== null && tripDetail === null) {
      return (
        <section class="screen" role="status" aria-label="Загружаем активную поездку">
          <span class="sr-only">Загружаем активную поездку…</span>
          <div class="stack-sm">
            <div class="skeleton skeleton-title" />
            <div class="skeleton skeleton-label" />
          </div>
          <div class="list skeleton-list">
            <div class="skeleton-list-row">
              <div class="skeleton skeleton-line-lg" />
              <div class="skeleton skeleton-line-sm" />
            </div>
            <div class="skeleton-list-row">
              <div class="skeleton skeleton-line-md" />
              <div class="skeleton skeleton-line-sm" />
            </div>
            <div class="skeleton-list-row">
              <div class="skeleton skeleton-line-md" />
              <div class="skeleton skeleton-line-sm" />
            </div>
          </div>
        </section>
      );
    }

    return (
      <section class="screen">
        <header class="screen-header">
          <div>
            <h1 class="page-title">Участники</h1>
            <p class="page-subtitle">{bootstrap.group.title}</p>
          </div>
        </header>

        {!admin ? (
          <div class="card empty-state">
            <h2>Нет активной поездки</h2>
            <p>Администратор группы может создать новую поездку.</p>
          </div>
        ) : (
          <form
            class="card stack"
            onSubmit={(event) => {
              event.preventDefault();

              if (!validTripFields || (copyFamilies && copyId === null)) {
                return;
              }

              void run(
                "create",
                () => createTrip(groupId, {
                  name: name.trim(),
                  timezone: timezone.trim(),
                  copy_from_trip_id: copyFamilies ? copyId : null,
                }),
                onTripCreated,
              );
            }}
          >
            <h2 class="card-title">Новая поездка</h2>

            <fieldset class="stack" disabled={busy !== null}>
              {tripFields}

              {closedTrips.length > 0 && (
                <>
                  <label class="checkbox-row">
                    <input
                      type="checkbox"
                      checked={copyFamilies}
                      onChange={(event) => {
                        hapticImpact("light");
                        setCopyFamilies(event.currentTarget.checked);
                        clearError("create");
                      }}
                    />
                    <span>
                      Скопировать семьи из поездки
                      {closedTrips.length === 1
                        ? ` «${closedTrips[0].name}»`
                        : ""}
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

              {renderError("create")}

              <button
                type="submit"
                class="btn btn-primary btn-block"
                disabled={!validTripFields || (copyFamilies && copyId === null)}
              >
                {busy === "create" ? "Создание…" : "Создать поездку"}
              </button>
            </fieldset>
          </form>
        )}
      </section>
    );
  }

  const { trip, members, expenses } = detail;
  const parsedPersons = parsePersonsX100(persons);
  const activeCount = members.filter((member) => member.is_active).length;

  const orderedMembers = detail.viewer_member_id === null
    ? members
    : [
        ...members.filter((member) => member.id === detail.viewer_member_id),
        ...members.filter((member) => member.id !== detail.viewer_member_id),
      ];

  function togglePeriods(memberId: number): void {
    hapticImpact("light");
    setOpenPeriods((current) => ({
      ...current,
      [memberId]: !current[memberId],
    }));
  }

  return (
    <section class="screen">
      <header class="screen-header">
        <div>
          <h1 class="page-title">Участники</h1>
          <p class="page-subtitle">{trip.name}</p>
        </div>
      </header>

      {!detail.viewer_is_active && (
        <div class="card stack-sm">
          <form
            class="stack"
            onSubmit={(event) => {
              event.preventDefault();

              if (!parsedPersons.ok) {
                return;
              }

              void run(
                "join",
                () => joinTrip(groupId, trip.id, {
                  persons_x100: parsedPersons.value,
                  start_mode: hasPriorPeriods ? "now" : startMode,
                  ...(viewer ? { display_name: viewer.display_name } : {}),
                }),
                (updated) => onTripUpdated(updated, "Вы присоединились к поездке."),
              );
            }}
          >
            <fieldset class="stack" disabled={busy !== null || editor !== null}>
              <label class="field">
                <span>Размер вашей семьи</span>
                <input
                  type="text"
                  inputMode="decimal"
                  autoComplete="off"
                  placeholder="Например, 2,5"
                  maxLength={32}
                  value={persons}
                  aria-invalid={!parsedPersons.ok}
                  onInput={(event) => {
                    setPersons(event.currentTarget.value);
                    clearError("join");
                  }}
                />

                {parsedPersons.ok ? (
                  <span class="field-hint">Можно указать дробную долю.</span>
                ) : (
                  <span class="field-error">{parsedPersons.error}</span>
                )}
              </label>

              {hasPriorPeriods ? (
                <p class="hint">
                  Повторное присоединение начнёт новый период участия
                  с текущего момента или после окончания предыдущего периода.
                </p>
              ) : expenses.length > 0 ? (
                <div class="stack-sm">
                  <span class="field-label">Когда начать участие</span>
                  <div class="segmented" role="group" aria-label="Начало участия">
                    <button
                      type="button"
                      aria-pressed={startMode === "trip_start"}
                      onClick={() => {
                        hapticImpact("light");
                        setStartMode("trip_start");
                      }}
                    >
                      С начала
                    </button>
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
                  </div>
                  <p class="hint">
                    {startMode === "trip_start"
                      ? "Предыдущие общие траты будут пересчитаны с учётом вашей семьи."
                      : "Предыдущие общие траты останутся без изменений."}
                  </p>
                </div>
              ) : (
                <p class="hint">Участие начнётся с начала поездки.</p>
              )}

              {renderError("join")}

              <button
                type="submit"
                class="btn btn-primary btn-block"
                disabled={!parsedPersons.ok}
              >
                {busy === "join" ? "Присоединение…" : "Присоединиться"}
              </button>
            </fieldset>
          </form>
        </div>
      )}

      <section class="section">
        <div class="section-heading">
          <h2 class="section-title">Семьи</h2>
          <span class="muted text-small">
            {activeCount} из {members.length} активны
          </span>
        </div>

        {orderedMembers.length === 0 ? (
          <div class="card empty-state">
            <h3>Пока нет участников</h3>
            <p>Присоединитесь к поездке, чтобы начать учёт расходов.</p>
          </div>
        ) : (
          <div class="list">
            {orderedMembers.map((member) => {
              const isMe = member.id === detail.viewer_member_id;
              const editing = admin && editor?.memberId === member.id;
              const periodsExpanded = !!openPeriods[member.id];
              const periodsId = `member-periods-${member.id}`;

              return (
                <article
                  key={member.id}
                  class="member-item"
                >
                  {!editing ? (
                    <>
                      <div class="member-row-main">
                        <div class="member-row-info">
                          <div class="row-title">
                            <span>{member.display_name}</span>
                            {isMe && (
                              <span class="badge badge-info badge-xs">вы</span>
                            )}
                          </div>

                          <div class="member-meta-inline">
                            <span
                              class={
                                member.is_active
                                  ? "member-count-text member-count-active"
                                  : "member-count-text"
                              }
                            >
                              {member.is_active && member.current_persons_x100 !== null
                                ? formatPersonsLabel(member.current_persons_x100)
                                : member.is_active
                                  ? "участвует"
                                  : "вышел"}
                            </span>

                            <span class="member-dot" aria-hidden="true">·</span>

                            <button
                              type="button"
                              class="disclosure-summary"
                              aria-expanded={periodsExpanded}
                              aria-controls={periodsId}
                              onClick={() => togglePeriods(member.id)}
                            >
                              <span>Периоды ({member.periods.length})</span>
                              <svg
                                class="disclosure-chevron"
                                viewBox="0 0 24 24"
                                fill="none"
                                stroke="currentColor"
                                stroke-width="2"
                                stroke-linecap="round"
                                stroke-linejoin="round"
                                aria-hidden="true"
                              >
                                <path d="M6 9l6 6 6-6" />
                              </svg>
                            </button>
                          </div>
                        </div>

                        {admin && (
                          <div class="member-row-actions">
                            <button
                              type="button"
                              class="member-edit-btn"
                              aria-label={`Изменить ${member.display_name}`}
                              disabled={busy !== null || editor !== null}
                              onClick={() => openEditor(member)}
                            >
                              <svg
                                width="17"
                                height="17"
                                viewBox="0 0 24 24"
                                fill="none"
                                stroke="currentColor"
                                stroke-width="1.9"
                                stroke-linecap="round"
                                stroke-linejoin="round"
                                aria-hidden="true"
                              >
                                <path d="M12 20h9" />
                                <path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" />
                              </svg>
                            </button>
                          </div>
                        )}
                      </div>

                      <div
                        class={
                          periodsExpanded
                            ? "collapsible is-open"
                            : "collapsible"
                        }
                        id={periodsId}
                        aria-hidden={!periodsExpanded}
                      >
                        <div class="collapsible-inner">
                          <div class="stack-sm disclosure-body">
                            {member.periods.length === 0 ? (
                              <p class="muted text-small">Периодов участия нет.</p>
                            ) : (
                              [...member.periods]
                                .sort((a, b) => a.start_at - b.start_at)
                                .map((period) => (
                                  <div key={period.id} class="period-row">
                                    <span class="period-dates">
                                      {formatTimestamp(period.start_at, trip.timezone)}
                                      {" — "}
                                      {period.end_at === null
                                        ? "сейчас"
                                        : formatTimestamp(period.end_at, trip.timezone)}
                                    </span>
                                    <span class="period-count">
                                      {formatPersonsLabel(period.persons_x100)}
                                    </span>
                                  </div>
                                ))
                            )}
                          </div>
                        </div>
                      </div>
                    </>
                  ) : (
                    <div class="row-title" style={{ marginBottom: "4px" }}>
                      <span>{member.display_name}</span>
                      {isMe && (
                        <span class="badge badge-info badge-xs">вы</span>
                      )}
                    </div>
                  )}

                  {editing && editor && (() => {
                    const quickParsed = parsePersonsX100(editor.quickPersons);
                    const quickChanged =
                      !editor.periodsTouched &&
                      editor.quickPersons.trim() !== editor.initialQuickPersons.trim();
                    const nameChanged =
                      editor.name.trim() !== member.display_name;
                    const canSave =
                      editor.name.trim().length > 0 &&
                      (nameChanged || quickChanged || editor.periodsTouched) &&
                      (!quickChanged || quickParsed.ok);

                    return (
                      <form
                        class="stack"
                        noValidate
                        onSubmit={(event) => {
                          event.preventDefault();
                          saveMember(member);
                        }}
                      >
                        <fieldset class="stack" disabled={busy !== null}>
                          <label class="field">
                            <span>Имя</span>
                            <input
                              type="text"
                              maxLength={80}
                              value={editor.name}
                              onInput={(event) => {
                                setEditor({ ...editor, name: event.currentTarget.value });
                                clearError("member");
                              }}
                            />
                          </label>

                          {!editor.periodsTouched && (
                            <div class="field">
                              <span class="field-label">Сколько человек</span>
                              <div class="stepper">
                                <button
                                  type="button"
                                  class="stepper-btn"
                                  aria-label="Уменьшить на 1"
                                  disabled={!quickParsed.ok || quickParsed.value <= 100}
                                  onClick={() => stepQuickPersons(-1)}
                                >
                                  −
                                </button>
                                <input
                                  type="text"
                                  class="stepper-input"
                                  inputMode="decimal"
                                  autoComplete="off"
                                  maxLength={16}
                                  placeholder="—"
                                  aria-label="Сколько человек"
                                  value={editor.quickPersons}
                                  aria-invalid={
                                    editor.quickPersons.trim().length > 0 &&
                                    !quickParsed.ok
                                  }
                                  onInput={(event) => {
                                    setEditor({
                                      ...editor,
                                      quickPersons: event.currentTarget.value,
                                    });
                                    clearError("member");
                                  }}
                                />
                                <button
                                  type="button"
                                  class="stepper-btn"
                                  aria-label="Увеличить на 1"
                                  disabled={quickParsed.ok && quickParsed.value >= 10_000}
                                  onClick={() => stepQuickPersons(1)}
                                >
                                  +
                                </button>
                              </div>

                              {editor.quickPersons.trim().length > 0 && !quickParsed.ok && (
                                <span class="field-error">{quickParsed.error}</span>
                              )}

                              {quickChanged && quickParsed.ok && editor.hasActivePeriod && (
                                <div class="stack-sm" style={{ marginTop: "4px" }}>
                                  <div
                                    class="segmented segmented-sm"
                                    role="group"
                                    aria-label="С какого момента применить"
                                  >
                                    <button
                                      type="button"
                                      aria-pressed={editor.quickApplyMode === "from_now"}
                                      onClick={() => {
                                        hapticImpact("light");
                                        setEditor({
                                          ...editor,
                                          quickApplyMode: "from_now",
                                        });
                                      }}
                                    >
                                      С этого момента
                                    </button>
                                    <button
                                      type="button"
                                      aria-pressed={editor.quickApplyMode === "all_time"}
                                      onClick={() => {
                                        hapticImpact("light");
                                        setEditor({
                                          ...editor,
                                          quickApplyMode: "all_time",
                                        });
                                      }}
                                    >
                                      С начала периода
                                    </button>
                                  </div>
                                  <span class="field-hint">
                                    {editor.quickApplyMode === "from_now"
                                      ? "Прошлые траты останутся без изменений."
                                      : "Общие траты этого периода пересчитаются."}
                                  </span>
                                </div>
                              )}

                              {quickChanged && quickParsed.ok && !editor.hasActivePeriod && (
                                <span class="field-hint">
                                  Вернёт семью в поездку с текущего момента.
                                </span>
                              )}
                            </div>
                          )}

                          <div class="inline-divider">
                            <button
                              type="button"
                              class="disclosure-summary"
                              aria-expanded={editor.advancedPeriods}
                              onClick={() => toggleAdvancedPeriods(member)}
                            >
                              <span>Даты и периоды ({editor.periods.length})</span>
                              <svg
                                class="disclosure-chevron"
                                viewBox="0 0 24 24"
                                fill="none"
                                stroke="currentColor"
                                stroke-width="2"
                                stroke-linecap="round"
                                stroke-linejoin="round"
                                aria-hidden="true"
                              >
                                <path d="M6 9l6 6 6-6" />
                              </svg>
                            </button>

                            <div
                              class={
                                editor.advancedPeriods
                                  ? "collapsible is-open"
                                  : "collapsible"
                              }
                              aria-hidden={!editor.advancedPeriods}
                            >
                              <div class="collapsible-inner">
                                <div class="period-editor-list">
                                  <span class="field-hint">
                                    Время поездки · {editor.timezone}
                                  </span>

                                  {editor.periods.length === 0 && (
                                    <span class="field-hint">
                                      Периодов нет — семья не участвует в общих тратах.
                                    </span>
                                  )}

                                  {editor.periods.map((period, index) => {
                                    const parsed = parsePersonsX100(period.persons);

                                    return (
                                      <div key={period.key} class="period-editor-item">
                                        <div class="period-editor-head">
                                          <span class="period-editor-title">
                                            Период {index + 1}
                                          </span>
                                          <button
                                            type="button"
                                            class="btn btn-link btn-ghost-danger btn-sm"
                                            onClick={() => removePeriod(period.key)}
                                          >
                                            Удалить
                                          </button>
                                        </div>

                                        <label class="field">
                                          <span>Человек</span>
                                          <input
                                            type="text"
                                            inputMode="decimal"
                                            autoComplete="off"
                                            maxLength={32}
                                            value={period.persons}
                                            aria-invalid={!parsed.ok}
                                            onInput={(event) =>
                                              changePeriod(period.key, {
                                                persons: event.currentTarget.value,
                                              })
                                            }
                                          />
                                          {!parsed.ok && (
                                            <span class="field-error">{parsed.error}</span>
                                          )}
                                        </label>

                                        <label class="field">
                                          <span>Начало</span>
                                          <input
                                            type="datetime-local"
                                            required
                                            value={period.start}
                                            onInput={(event) =>
                                              changePeriod(period.key, {
                                                start: event.currentTarget.value,
                                              })
                                            }
                                          />
                                        </label>

                                        <label class="field">
                                          <span>Окончание</span>
                                          <input
                                            type="datetime-local"
                                            value={period.end}
                                            onInput={(event) =>
                                              changePeriod(period.key, {
                                                end: event.currentTarget.value,
                                              })
                                            }
                                          />
                                        </label>

                                        {period.end && (
                                          <button
                                            type="button"
                                            class="btn btn-link btn-sm"
                                            style={{ alignSelf: "flex-start" }}
                                            onClick={() => changePeriod(period.key, { end: "" })}
                                          >
                                            Сделать бессрочным
                                          </button>
                                        )}
                                      </div>
                                    );
                                  })}

                                  <button
                                    type="button"
                                    class="btn btn-secondary btn-sm btn-block"
                                    onClick={addPeriod}
                                  >
                                    + Добавить период
                                  </button>
                                </div>
                              </div>
                            </div>
                          </div>

                          {renderError("member")}

                          <div class="button-row">
                            <button
                              type="button"
                              class="btn btn-secondary"
                              onClick={() => {
                                setEditor(null);
                                clearError("member");
                              }}
                            >
                              Отмена
                            </button>
                            <button
                              type="submit"
                              class="btn btn-primary"
                              disabled={!canSave}
                            >
                              {busy === "member" ? "Сохранение…" : "Сохранить"}
                            </button>
                          </div>
                        </fieldset>
                      </form>
                    );
                  })()}
                </article>
              );
            })}
          </div>
        )}
      </section>
    </section>
  );
}

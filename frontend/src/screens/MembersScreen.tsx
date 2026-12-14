import { useEffect, useRef, useState } from "preact/hooks";

import {
  ApiError,
  closeTrip,
  createTrip,
  joinTrip,
  leaveTrip,
  updateMember,
  updateTrip,
} from "../api";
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
  onTripClosed: (closed: TripDetailResponse) => void;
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
  periods: PeriodDraft[];
}

interface TimezoneFieldProps {
  value: string;
  onChange: (value: string) => void;
}

type Action =
  | "create"
  | "join"
  | "leave"
  | "member"
  | "settings"
  | "close";

type Confirmation = "leave" | "close" | null;

const TIMEZONES = [
  "Europe/Kaliningrad",
  "Europe/Moscow",
  "Europe/Samara",
  "Asia/Yekaterinburg",
  "Asia/Omsk",
  "Asia/Novosibirsk",
  "Asia/Krasnoyarsk",
  "Asia/Irkutsk",
  "Asia/Yakutsk",
  "Asia/Vladivostok",
  "Asia/Sakhalin",
  "Asia/Magadan",
  "Asia/Kamchatka",
  "Asia/Almaty",
  "Asia/Tashkent",
  "Asia/Tbilisi",
  "Asia/Yerevan",
  "Asia/Bangkok",
  "Asia/Shanghai",
  "Asia/Tokyo",
  "Asia/Seoul",
  "Asia/Dubai",
  "Europe/Istanbul",
  "Europe/Minsk",
  "Europe/Berlin",
  "Europe/London",
  "UTC",
] as const;

function validTimezone(value: string): boolean {
  const timezone = value.trim();

  if (!timezone) {
    return false;
  }

  try {
    new Intl.DateTimeFormat("ru-RU", { timeZone: timezone }).format(0);
    return true;
  } catch {
    return false;
  }
}

function TimezoneField({ value, onChange }: TimezoneFieldProps) {
  const known = TIMEZONES.some((timezone) => timezone === value);
  const [manual, setManual] = useState(!known);

  return (
    <div class="stack-sm">
      <label class="field">
        <span>Часовой пояс</span>
        <select
          value={manual || !known ? "__manual" : value}
          onChange={(event) => {
            const next = event.currentTarget.value;

            if (next === "__manual") {
              setManual(true);
            } else {
              setManual(false);
              onChange(next);
            }
          }}
        >
          {TIMEZONES.map((timezone) => (
            <option key={timezone} value={timezone}>
              {timezone}
            </option>
          ))}
          <option value="__manual">Другой часовой пояс…</option>
        </select>
      </label>

      {(manual || !known) && (
        <label class="field">
          <span>Название часового пояса IANA</span>
          <input
            type="text"
            value={value}
            placeholder="Asia/Vladivostok"
            autoComplete="off"
            autoCapitalize="off"
            spellcheck={false}
            aria-invalid={!validTimezone(value)}
            onInput={(event) => onChange(event.currentTarget.value)}
          />
          {!validTimezone(value) && (
            <span class="field-error">
              Введите существующий часовой пояс, например Asia/Vladivostok.
            </span>
          )}
        </label>
      )}
    </div>
  );
}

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
    onTripClosed,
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
  const [confirmation, setConfirmation] = useState<Confirmation>(null);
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
    setConfirmation(null);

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

    setConfirmation(null);
    setError(null);

    setEditor({
      memberId: member.id,
      name: member.display_name,
      timezone: detail.trip.timezone,
      periodsVersion: member.periods_version,
      periods: [...member.periods]
        .sort((a, b) => a.start_at - b.start_at)
        .map((period) => createPeriodDraft(period, detail.trip.timezone)),
    });

    hapticImpact();
  }

  function changePeriod(key: string, patch: Partial<PeriodDraft>): void {
    clearError("member");

    setEditor((current) => current && ({
      ...current,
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
    setEditor({ ...editor, periods: [...editor.periods, period] });
  }

  function removePeriod(key: string): void {
    clearError("member");

    setEditor((current) => current && ({
      ...current,
      periods: current.periods.filter((period) => period.key !== key),
    }));
  }

  function saveMember(member: MemberDTO): void {
    if (!detail || !editor || !admin || editor.memberId !== member.id) {
      return;
    }

    const draft = editor;
    const trip = detail.trip;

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

        const periods = parsePeriods(draft);
        const payload: UpdateMemberRequest = {};

        if (displayName !== member.display_name) {
          payload.display_name = displayName;
        }

        if (periodsChanged(member.periods, periods)) {
          payload.periods = periods;
          payload.expected_periods_version = draft.periodsVersion;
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
            clearError(detail ? "settings" : "create");
          }}
        />
      </label>

      <TimezoneField
        value={timezone}
        onChange={(value) => {
          setTimezone(value);
          clearError(detail ? "settings" : "create");
        }}
      />
    </>
  );

  if (!detail) {
    if (bootstrap.active_trip_id !== null && tripDetail === null) {
      return (
        <section class="screen">
          <div class="loading-state" role="status">
            <span class="spinner" />
            <p>Загружаем активную поездку…</p>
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
          <p class="page-subtitle">{trip.name} · {trip.timezone}</p>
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
                      onClick={() => setStartMode("trip_start")}
                    >
                      С начала
                    </button>
                    <button
                      type="button"
                      aria-pressed={startMode === "now"}
                      onClick={() => setStartMode("now")}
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
          <div class="cards-list">
            {orderedMembers.map((member) => {
              const isMe = member.id === detail.viewer_member_id;
              const editing = admin && editor?.memberId === member.id;
              const periodsExpanded = !!openPeriods[member.id];
              const periodsId = `member-periods-${member.id}`;

              return (
                <article
                  key={member.id}
                  class={editing ? "card stack-sm" : "card stack-sm member-card"}
                >
                  <div class="section-heading">
                    <div class="grow">
                      <div class="row-title">
                        <span>{member.display_name}</span>
                        {isMe && (
                          <span class="badge badge-info badge-xs">вы</span>
                        )}
                      </div>
                    </div>

                    {!editing && admin && (
                      <button
                        type="button"
                        class="btn btn-secondary btn-xs"
                        disabled={busy !== null || editor !== null}
                        onClick={() => openEditor(member)}
                      >
                        Изм.
                      </button>
                    )}
                  </div>

                  {!editing && (
                    <>
                      <div class="member-footer">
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

                        {isMe &&
                          detail.viewer_is_active &&
                          confirmation !== "leave" && (
                            <button
                              type="button"
                              class="btn btn-link btn-ghost-danger btn-sm"
                              disabled={busy !== null || editor !== null}
                              onClick={() => {
                                clearError("leave");
                                setConfirmation("leave");
                                hapticImpact("medium");
                              }}
                            >
                              {busy === "leave" ? "Выход…" : "Выйти"}
                            </button>
                          )}
                      </div>

                      {periodsExpanded && (
                        <div class="stack-sm disclosure-body" id={periodsId}>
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
                      )}

                      {isMe && confirmation === "leave" && (
                        <div class="alert-warn stack-sm">
                          <strong>Выйти из поездки?</strong>
                          <p>
                            Новые общие траты не будут начисляться на вашу семью. История
                            расчётов сохранится.
                          </p>
                          <div class="button-row">
                            <button
                              type="button"
                              class="btn btn-secondary btn-sm"
                              disabled={busy !== null}
                              onClick={() => setConfirmation(null)}
                            >
                              Остаться
                            </button>
                            <button
                              type="button"
                              class="btn btn-danger btn-sm"
                              disabled={busy !== null}
                              onClick={() =>
                                void run(
                                  "leave",
                                  () => leaveTrip(groupId, trip.id),
                                  (updated) => onTripUpdated(updated, "Вы вышли из поездки."),
                                )
                              }
                            >
                              Да, выйти
                            </button>
                          </div>
                        </div>
                      )}

                      {isMe && renderError("leave")}
                    </>
                  )}

                  {editing && editor && (
                    <form
                      class="stack"
                      onSubmit={(event) => {
                        event.preventDefault();
                        saveMember(member);
                      }}
                    >
                      <fieldset class="stack" disabled={busy !== null}>
                        <label class="field">
                          <span>Имя семьи</span>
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

                        <p class="hint">
                          Время поездки — {editor.timezone}. Начало периода включено,
                          окончание исключено. Соседние периоды могут иметь общую границу.
                        </p>

                        <div class="alert-info">
                          Изменение периодов пересчитает общие траты за соответствующие даты.
                        </div>

                        {editor.periods.length === 0 && (
                          <div class="alert-warn">
                            У семьи нет периодов участия. После сохранения она
                            не будет участвовать в автоматическом распределении.
                          </div>
                        )}

                        {editor.periods.map((period, index) => {
                          const parsed = parsePersonsX100(period.persons);

                          return (
                            <div key={period.key} class="period-card">
                              <h4>Период {index + 1}</h4>

                              <label class="field">
                                <span>Размер семьи</span>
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
                                <span>Окончание · необязательно</span>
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
                                  class="btn btn-ghost"
                                  onClick={() => changePeriod(period.key, { end: "" })}
                                >
                                  Убрать дату окончания
                                </button>
                              )}

                              <button
                                type="button"
                                class="btn btn-danger-light"
                                onClick={() => removePeriod(period.key)}
                              >
                                Удалить период
                              </button>
                            </div>
                          );
                        })}

                        <button
                          type="button"
                          class="btn btn-outline btn-block"
                          onClick={addPeriod}
                        >
                          + Добавить период
                        </button>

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
                            disabled={!editor.name.trim()}
                          >
                            {busy === "member" ? "Сохранение…" : "Сохранить"}
                          </button>
                        </div>
                      </fieldset>
                    </form>
                  )}
                </article>
              );
            })}
          </div>
        )}
      </section>

      {admin && (
        <>
          <section class="section">
            <div class="section-heading">
              <h2 class="section-title">Настройки поездки</h2>
              <span class="badge badge-muted badge-xs">админ</span>
            </div>

            <div class="card stack">
              <form
                class="stack"
                onSubmit={(event) => {
                  event.preventDefault();

                  if (!validTripFields || editor) {
                    return;
                  }

                  void run(
                    "settings",
                    () => updateTrip(groupId, trip.id, {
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
                <fieldset class="stack" disabled={busy !== null || editor !== null}>
                  {tripFields}

                  {timezone.trim() !== trip.timezone && (
                    <p class="alert-info">
                      Даты и время будут отображаться в новом часовом поясе.
                    </p>
                  )}

                  {renderError("settings")}

                  <button
                    type="submit"
                    class="btn btn-primary btn-block"
                    disabled={
                      !validTripFields ||
                      (name.trim() === trip.name && timezone.trim() === trip.timezone)
                    }
                  >
                    {busy === "settings" ? "Сохранение…" : "Сохранить настройки"}
                  </button>
                </fieldset>
              </form>
            </div>
          </section>

          <section class="section">
            <div class="card card-danger stack-sm">
              <h2 class="card-title">Завершить поездку</h2>
              <p class="hint">
                Поездка перейдёт в архив, а добавление и изменение трат закроется.
              </p>

              {confirmation === "close" ? (
                <div class="alert-warn stack-sm">
                  <strong>Завершить поездку «{trip.name}»?</strong>
                  <div class="button-row">
                    <button
                      type="button"
                      class="btn btn-secondary"
                      disabled={busy !== null}
                      onClick={() => setConfirmation(null)}
                    >
                      Отмена
                    </button>
                    <button
                      type="button"
                      class="btn btn-danger"
                      disabled={busy !== null || editor !== null}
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
                  disabled={busy !== null || editor !== null}
                  onClick={() => {
                    clearError("close");
                    setConfirmation("close");
                    hapticImpact("medium");
                  }}
                >
                  {busy === "close" ? "Завершение…" : "Завершить поездку"}
                </button>
              )}

              {renderError("close")}
            </div>
          </section>
        </>
      )}
    </section>
  );
}

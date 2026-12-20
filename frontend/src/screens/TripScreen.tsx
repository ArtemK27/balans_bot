import { useEffect, useRef, useState } from "preact/hooks";

import {
  ApiError,
  closeTrip,
  leaveTrip,
  updateMember,
  updateTrip,
} from "../api";
import { BottomSheet } from "../components/BottomSheet";
import { TimezoneField, validTimezone } from "../components/TimezoneField";
import { hapticImpact, hapticNotification } from "../telegram";
import type {
  MemberDTO,
  PeriodDTO,
  PeriodInputDTO,
  TripDetailResponse,
  UpdateMemberRequest,
  UpdateTripRequest,
} from "../types";
import {
  dateTimeLocalToTimestamp,
  formatDayLabel,
  formatPersons,
  formatPersonsLabel,
  formatRubles,
  formatTimestamp,
  generateUuid,
  parsePersonsX100,
  timestampToDateTimeLocal,
} from "../utils/money";

export interface TripScreenProps {
  groupId: number;
  tripDetail: TripDetailResponse;
  isAdmin: boolean;
  busy: boolean;
  onTripUpdated: (updated: TripDetailResponse, message: string) => void;
  onTripClosed: (closed: TripDetailResponse) => void;
  onReloadTrip: () => Promise<void>;
  onReviewExpenses: () => void;
  onOpenJoin: () => void;
  onToast: (msg: string) => void;
}

const INACTIVITY_PRESETS = [0, 3, 5, 7] as const;

type Action = "member" | "settings" | "reminder" | "leave" | "close" | "reload";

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

function createPeriodDraft(period: PeriodDTO, timezone: string): PeriodDraft {
  return {
    key: `period-${period.id}`,
    persons: formatPersons(period.persons_x100),
    start: timestampToDateTimeLocal(period.start_at, timezone),
    end:
      period.end_at === null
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
  if (
    original !== null &&
    timestampToDateTimeLocal(original, timezone) === value
  ) {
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

function describeError(reason: unknown, action: Action): string {
  if (reason instanceof ApiError) {
    if (reason.status === 422 && action === "member") {
      if (
        /без активных участников|без участников|by_family_auto/i.test(
          reason.detail,
        )
      ) {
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

export function TripScreen({
  groupId,
  tripDetail,
  isAdmin,
  busy: parentBusy,
  onTripUpdated,
  onTripClosed,
  onReloadTrip,
  onReviewExpenses,
  onOpenJoin,
  onToast,
}: TripScreenProps) {
  const { trip, members, expenses, viewer_member_id, viewer_is_active } =
    tripDetail;
  const me = members.find((member) => member.id === viewer_member_id);
  const activeCount = members.filter((member) => member.is_active).length;
  const reviewExpenses = expenses.filter((expense) => expense.needs_review);

  const orderedMembers =
    viewer_member_id === null
      ? members
      : [
          ...members.filter((member) => member.id === viewer_member_id),
          ...members.filter((member) => member.id !== viewer_member_id),
        ];

  const [openPeriods, setOpenPeriods] = useState<Record<number, boolean>>({});
  const [editor, setEditor] = useState<MemberDraft | null>(null);
  const [editTripOpen, setEditTripOpen] = useState(false);
  const [tripName, setTripName] = useState(trip.name);
  const [tripTimezone, setTripTimezone] = useState(trip.timezone);
  const [tzExpanded, setTzExpanded] = useState(false);

  const [reminderOpen, setReminderOpen] = useState(false);
  const [reminderDays, setReminderDays] = useState(
    trip.inactivity_reminder_days,
  );

  const [confirmLeaveOpen, setConfirmLeaveOpen] = useState(false);
  const [confirmCloseOpen, setConfirmCloseOpen] = useState(false);

  const [busy, setBusy] = useState<Action | null>(null);
  const [error, setError] = useState<{
    action: Action;
    message: string;
  } | null>(null);

  const lock = useRef(false);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const isBusy = parentBusy || busy !== null;

  function clearError(action: Action): void {
    setError((current) => (current?.action === action ? null : current));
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
          void onReloadTrip();
        } else if (
          action === "close" &&
          reason instanceof ApiError &&
          reason.status === 409
        ) {
          setConfirmCloseOpen(false);
          onToast(message);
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
    if (lock.current || isBusy) {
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

  function togglePeriods(memberId: number): void {
    hapticImpact("light");
    setOpenPeriods((current) => ({
      ...current,
      [memberId]: !current[memberId],
    }));
  }

  function openMemberEditor(member: MemberDTO): void {
    if (!isAdmin || isBusy) {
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
      timezone: trip.timezone,
      periodsVersion: member.periods_version,
      quickPersons: initialQuick,
      initialQuickPersons: initialQuick,
      quickApplyMode: "from_now",
      hasActivePeriod: member.is_active,
      advancedPeriods: false,
      periodsTouched: false,
      periods: [...member.periods]
        .sort((a, b) => a.start_at - b.start_at)
        .map((period) => createPeriodDraft(period, trip.timezone)),
    });

    hapticImpact("light");
  }

  function stepQuickPersons(delta: number): void {
    if (!editor) {
      return;
    }

    const parsed = parsePersonsX100(editor.quickPersons);
    const base = parsed.ok ? parsed.value : delta > 0 ? 0 : 100;
    const next = Math.max(100, Math.min(10_000, base + delta * 100));

    clearError("member");
    hapticImpact("light");
    setEditor({
      ...editor,
      quickPersons: formatPersons(next),
    });
  }

  function changePeriod(key: string, patch: Partial<PeriodDraft>): void {
    clearError("member");

    setEditor(
      (current) =>
        current && {
          ...current,
          periodsTouched: true,
          periods: current.periods.map((period) =>
            period.key === key ? { ...period, ...patch } : period,
          ),
        },
    );
  }

  function addPeriod(): void {
    if (!editor) {
      return;
    }

    const last = editor.periods[editor.periods.length - 1];
    const start =
      last?.end ||
      timestampToDateTimeLocal(
        editor.periods.length === 0
          ? trip.start_at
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

    setEditor(
      (current) =>
        current && {
          ...current,
          periodsTouched: true,
          periods: current.periods.filter((period) => period.key !== key),
        },
    );
  }

  function toggleAdvancedPeriods(member: MemberDTO): void {
    if (!editor) {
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
          const synced = buildQuickPeriods(member, editor, trip.start_at);
          hapticImpact("light");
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
          // Если быстрое слияние не применимо, раскрываем текущие периоды.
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
    if (!editor || !isAdmin || editor.memberId !== member.id) {
      return;
    }

    const draft = editor;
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

        if (
          payload.display_name === undefined &&
          payload.periods === undefined
        ) {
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

  function openEditTripSheet(): void {
    if (!isAdmin || isBusy) {
      return;
    }
    hapticImpact("light");
    clearError("settings");
    setTripName(trip.name);
    setTripTimezone(trip.timezone);
    setTzExpanded(false);
    setEditTripOpen(true);
  }

  function openReminderSheet(): void {
    if (!isAdmin || isBusy) {
      return;
    }
    hapticImpact("light");
    clearError("reminder");
    setReminderDays(trip.inactivity_reminder_days);
    setReminderOpen(true);
  }

  const reminderOptions = INACTIVITY_PRESETS.includes(
    trip.inactivity_reminder_days as (typeof INACTIVITY_PRESETS)[number],
  )
    ? [...INACTIVITY_PRESETS]
    : [...INACTIVITY_PRESETS, trip.inactivity_reminder_days].sort(
        (a, b) => a - b,
      );

  const editingMember = editor
    ? members.find((m) => m.id === editor.memberId) ?? null
    : null;

  const validTripFields =
    tripName.trim().length > 0 &&
    tripName.trim().length <= 120 &&
    validTimezone(tripTimezone);
  const tripDirty =
    tripName.trim() !== trip.name || tripTimezone.trim() !== trip.timezone;

  const startLabel = formatDayLabel(
    trip.start_at,
    trip.timezone,
    Math.floor(Date.now() / 1000),
  );

  return (
    <main class="screen">
      <header class="screen-header">
        <div>
          <h1 class="page-title">{trip.name}</h1>
          <p class="page-subtitle">
            с {startLabel} · {activeCount} из {members.length} активны
          </p>
        </div>
      </header>

      <section class="section">
        <div class="section-heading">
          <h2 class="section-title">Моё участие</h2>
        </div>

        <div class="card participation-card">
          {viewer_is_active ? (
            <div class="participation-row">
              <div class="participation-info">
                <span class="participation-status">
                  <span
                    class="status-dot status-dot-active"
                    aria-hidden="true"
                  />
                  <span>Вы участвуете</span>
                </span>
                {me?.current_persons_x100 != null && (
                  <span class="hint text-small">
                    Доля: {formatPersonsLabel(me.current_persons_x100)}
                  </span>
                )}
              </div>

              <button
                type="button"
                class="btn btn-link btn-ghost-danger btn-sm"
                disabled={isBusy}
                onClick={() => {
                  clearError("leave");
                  hapticImpact("medium");
                  setConfirmLeaveOpen(true);
                }}
              >
                Выйти
              </button>
            </div>
          ) : me ? (
            <div class="participation-row">
              <div class="participation-info">
                <span class="participation-status">
                  <span class="status-dot" aria-hidden="true" />
                  <span>Участие завершено</span>
                </span>
                <span class="hint text-small">
                  Новые общие траты на вас не начисляются
                </span>
              </div>

              <button
                type="button"
                class="btn btn-primary btn-sm"
                disabled={isBusy}
                onClick={() => {
                  hapticImpact("light");
                  onOpenJoin();
                }}
              >
                Вернуться
              </button>
            </div>
          ) : (
            <div class="stack-sm">
              <p class="hint">
                Вы ещё не участвуете в общих тратах этой поездки.
              </p>
              <button
                type="button"
                class="btn btn-primary btn-block"
                disabled={isBusy}
                onClick={() => {
                  hapticImpact("medium");
                  onOpenJoin();
                }}
              >
                Присоединиться
              </button>
            </div>
          )}
        </div>
      </section>

      <section class="section">
        <div class="section-heading">
          <h2 class="section-title">Участники</h2>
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
              const isMe = member.id === viewer_member_id;
              const periodsExpanded = !!openPeriods[member.id];
              const periodsId = `member-periods-${member.id}`;

              return (
                <article key={member.id} class="member-item">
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
                          {member.is_active &&
                          member.current_persons_x100 !== null
                            ? formatPersonsLabel(member.current_persons_x100)
                            : member.is_active
                              ? "участвует"
                              : "вышел"}
                        </span>

                        <span class="member-dot" aria-hidden="true">
                          ·
                        </span>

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

                    {isAdmin && (
                      <div class="member-row-actions">
                        <button
                          type="button"
                          class="member-edit-btn"
                          aria-label={`Изменить ${member.display_name}`}
                          disabled={isBusy}
                          onClick={() => openMemberEditor(member)}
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
                      periodsExpanded ? "collapsible is-open" : "collapsible"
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
                                  {formatTimestamp(
                                    period.start_at,
                                    trip.timezone,
                                  )}
                                  {" — "}
                                  {period.end_at === null
                                    ? "сейчас"
                                    : formatTimestamp(
                                        period.end_at,
                                        trip.timezone,
                                      )}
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
                </article>
              );
            })}
          </div>
        )}
      </section>

      <section class="section">
        <div class="section-heading">
          <h2 class="section-title">Параметры поездки</h2>
        </div>

        <div class="list">
          {isAdmin ? (
            <>
              <button
                type="button"
                class="settings-row"
                disabled={isBusy}
                onClick={openEditTripSheet}
              >
                <span class="settings-row-left">
                  <svg
                    class="settings-row-icon"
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
                    <path d="M12 20h9" />
                    <path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" />
                  </svg>
                  <span class="settings-row-label">Название поездки</span>
                </span>
                <span class="settings-row-right">
                  <span class="settings-row-value">{trip.name}</span>
                  <svg
                    class="settings-row-chevron"
                    width="16"
                    height="16"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="2"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                    aria-hidden="true"
                  >
                    <path d="m9 18 6-6-6-6" />
                  </svg>
                </span>
              </button>

              <button
                type="button"
                class="settings-row"
                disabled={isBusy}
                onClick={openReminderSheet}
              >
                <span class="settings-row-left">
                  <svg
                    class="settings-row-icon"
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
                    <path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9" />
                    <path d="M10.3 21a1.94 1.94 0 0 0 3.4 0" />
                  </svg>
                  <span class="settings-row-label">Напоминание о простое</span>
                </span>
                <span class="settings-row-right">
                  <span class="settings-row-value">
                    {formatReminderOption(trip.inactivity_reminder_days)}
                  </span>
                  <svg
                    class="settings-row-chevron"
                    width="16"
                    height="16"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="2"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                    aria-hidden="true"
                  >
                    <path d="m9 18 6-6-6-6" />
                  </svg>
                </span>
              </button>
            </>
          ) : (
            <>
              <div class="settings-row is-static">
                <span class="settings-row-left">
                  <svg
                    class="settings-row-icon"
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
                    <rect x="3" y="4" width="18" height="18" rx="2" />
                    <path d="M16 2v4M8 2v4M3 10h18" />
                  </svg>
                  <span class="settings-row-label">Начало поездки</span>
                </span>
                <span class="settings-row-right">
                  <span class="settings-row-value">
                    {formatTimestamp(trip.start_at, trip.timezone)}
                  </span>
                </span>
              </div>

              <div class="settings-row is-static">
                <span class="settings-row-left">
                  <svg
                    class="settings-row-icon"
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
                    <path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9" />
                    <path d="M10.3 21a1.94 1.94 0 0 0 3.4 0" />
                  </svg>
                  <span class="settings-row-label">Напоминание о простое</span>
                </span>
                <span class="settings-row-right">
                  <span class="settings-row-value">
                    {formatReminderOption(trip.inactivity_reminder_days)}
                  </span>
                </span>
              </div>

              {reviewExpenses.length > 0 && (
                <button
                  type="button"
                  class="settings-row settings-row-warn"
                  disabled={isBusy}
                  onClick={onReviewExpenses}
                >
                  <span class="settings-row-left">
                    <svg
                      class="settings-row-icon"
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
                      <circle cx="12" cy="12" r="9" />
                      <path d="M9.5 9.5a2.5 2.5 0 0 1 4.8.9c0 1.6-2.3 2-2.3 3.3" />
                      <path d="M12 17h.01" />
                    </svg>
                    <span class="settings-row-label">
                      Траты «Уточнить» ({reviewExpenses.length})
                    </span>
                  </span>
                  <span class="settings-row-right">
                    <svg
                      class="settings-row-chevron"
                      width="16"
                      height="16"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      stroke-width="2"
                      stroke-linecap="round"
                      stroke-linejoin="round"
                      aria-hidden="true"
                    >
                      <path d="m9 18 6-6-6-6" />
                    </svg>
                  </span>
                </button>
              )}
            </>
          )}

          <button
            type="button"
            class="settings-row"
            disabled={isBusy}
            onClick={() => void handleReload()}
          >
            <span class="settings-row-left">
              <svg
                class="settings-row-icon"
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
                <path d="M21 12a9 9 0 1 1-2.64-6.36" />
                <path d="M21 3v6h-6" />
              </svg>
              <span class="settings-row-label">
                {busy === "reload" ? "Обновляем…" : "Обновить данные"}
              </span>
            </span>
          </button>
        </div>
      </section>

      {isAdmin && (
        <section class="section trip-danger-section">
          <div class="section-heading">
            <h2 class="section-title">Завершение поездки</h2>
          </div>

          <div class="card stack-sm">
            <p class="hint">
              Поездка перейдёт в архив, а добавление и правка трат закроются.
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
                  disabled={isBusy}
                  onClick={onReviewExpenses}
                >
                  Разобрать траты
                </button>
              </div>
            )}

            <button
              type="button"
              class="btn btn-danger-light btn-block"
              disabled={isBusy}
              onClick={() => {
                clearError("close");
                hapticImpact("medium");
                setConfirmCloseOpen(true);
              }}
            >
              Завершить поездку
            </button>
          </div>
        </section>
      )}

      {confirmLeaveOpen && (
        <BottomSheet
          title="Выйти из поездки?"
          subtitle={trip.name}
          busy={busy === "leave"}
          onClose={() => setConfirmLeaveOpen(false)}
        >
          <div class="stack">
            <p class="hint">
              Новые общие траты не будут начисляться на вашу семью, а история
              расчётов сохранится. Вы сможете вернуться в любой момент.
            </p>

            {error?.action === "leave" && (
              <div class="alert-error" role="alert">
                {error.message}
              </div>
            )}

            <div class="button-row">
              <button
                type="button"
                class="btn btn-secondary"
                disabled={busy === "leave"}
                onClick={() => {
                  hapticImpact("light");
                  setConfirmLeaveOpen(false);
                }}
              >
                Остаться
              </button>
              <button
                type="button"
                class="btn btn-danger"
                disabled={busy === "leave"}
                onClick={() =>
                  void run(
                    "leave",
                    () => leaveTrip(groupId, trip.id),
                    (updated) => {
                      setConfirmLeaveOpen(false);
                      onTripUpdated(updated, "Вы вышли из поездки.");
                    },
                  )
                }
              >
                {busy === "leave" ? "Выход…" : "Да, выйти"}
              </button>
            </div>
          </div>
        </BottomSheet>
      )}

      {confirmCloseOpen && isAdmin && (
        <BottomSheet
          title={
            reviewExpenses.length > 0
              ? "Всё равно завершить поездку?"
              : "Завершить поездку?"
          }
          subtitle={trip.name}
          busy={busy === "close"}
          onClose={() => setConfirmCloseOpen(false)}
        >
          <div class="stack">
            <p class="hint">
              {reviewExpenses.length > 0
                ? `Остались траты с пометкой «Уточнить» (${reviewExpenses.length}). После завершения поездка перейдёт в архив.`
                : "Поездка перейдёт в архив, а добавление и изменение трат закроется. При необходимости её можно будет вернуть из архива."}
            </p>

            {error?.action === "close" && (
              <div class="alert-error" role="alert">
                {error.message}
              </div>
            )}

            <div class="button-row">
              <button
                type="button"
                class="btn btn-secondary"
                disabled={busy === "close"}
                onClick={() => {
                  hapticImpact("light");
                  setConfirmCloseOpen(false);
                }}
              >
                Отмена
              </button>
              <button
                type="button"
                class="btn btn-danger"
                disabled={busy === "close"}
                onClick={() =>
                  void run(
                    "close",
                    () =>
                      closeTrip(groupId, trip.id, {
                        force: reviewExpenses.length > 0,
                      }),
                    (closed) => {
                      setConfirmCloseOpen(false);
                      onTripClosed(closed);
                    },
                  )
                }
              >
                {busy === "close"
                  ? "Завершение…"
                  : reviewExpenses.length > 0
                    ? "Всё равно завершить"
                    : "Да, завершить"}
              </button>
            </div>
          </div>
        </BottomSheet>
      )}

      {editTripOpen && isAdmin && (
        <BottomSheet
          title="Параметры поездки"
          busy={busy === "settings"}
          onClose={() => setEditTripOpen(false)}
        >
          <form
            class="stack"
            onSubmit={(event) => {
              event.preventDefault();

              if (!validTripFields || !tripDirty || busy !== null) {
                return;
              }

              const patch: UpdateTripRequest = {};
              if (tripName.trim() !== trip.name) {
                patch.name = tripName.trim();
              }
              if (tripTimezone.trim() !== trip.timezone) {
                patch.timezone = tripTimezone.trim();
              }

              hapticImpact("medium");
              void run(
                "settings",
                () => updateTrip(groupId, trip.id, patch),
                (updated) => {
                  setEditTripOpen(false);
                  onTripUpdated(updated, "Параметры поездки сохранены.");
                },
              );
            }}
          >
            <fieldset class="stack" disabled={busy === "settings"}>
              <label class="field">
                <span>Название поездки</span>
                <input
                  type="text"
                  maxLength={120}
                  placeholder="Например, Байкал"
                  value={tripName}
                  onInput={(event) => {
                    setTripName(event.currentTarget.value);
                    clearError("settings");
                  }}
                />
              </label>

              <div class="inline-divider">
                <button
                  type="button"
                  class="disclosure-summary"
                  aria-expanded={tzExpanded}
                  onClick={() => {
                    hapticImpact("light");
                    setTzExpanded((v) => !v);
                  }}
                >
                  <span>Часовой пояс · {tripTimezone}</span>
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
                  class={tzExpanded ? "collapsible is-open" : "collapsible"}
                  aria-hidden={!tzExpanded}
                >
                  <div class="collapsible-inner">
                    <div class="stack-sm disclosure-body">
                      <TimezoneField
                        value={tripTimezone}
                        onChange={(value) => {
                          setTripTimezone(value);
                          clearError("settings");
                        }}
                      />
                      {tripTimezone.trim() !== trip.timezone && (
                        <p class="alert-info">
                          Даты и время будут отображаться в новом часовом поясе.
                        </p>
                      )}
                    </div>
                  </div>
                </div>
              </div>

              {error?.action === "settings" && (
                <div class="alert-error" role="alert">
                  {error.message}
                </div>
              )}

              <button
                type="submit"
                class="btn btn-primary btn-block"
                disabled={!validTripFields || !tripDirty || busy === "settings"}
              >
                {busy === "settings" ? "Сохранение…" : "Сохранить"}
              </button>
            </fieldset>
          </form>
        </BottomSheet>
      )}

      {reminderOpen && isAdmin && (
        <BottomSheet
          title="Напоминание о простое"
          busy={busy === "reminder"}
          onClose={() => setReminderOpen(false)}
        >
          <div class="stack">
            <p class="hint">
              Бот один раз тихо напомнит в групповой чат, если в поездке долго
              не добавляют новые траты.
            </p>

            <div
              class="chips"
              role="group"
              aria-label="Напоминание о простое"
            >
              {reminderOptions.map((days) => (
                <button
                  key={days}
                  type="button"
                  class="chip"
                  aria-pressed={reminderDays === days}
                  disabled={busy === "reminder"}
                  onClick={() => {
                    hapticImpact("light");
                    setReminderDays(days);
                    clearError("reminder");
                  }}
                >
                  {formatReminderOption(days)}
                </button>
              ))}
            </div>

            {error?.action === "reminder" && (
              <div class="alert-error" role="alert">
                {error.message}
              </div>
            )}

            <button
              type="button"
              class="btn btn-primary btn-block"
              disabled={
                reminderDays === trip.inactivity_reminder_days ||
                busy === "reminder"
              }
              onClick={() => {
                hapticImpact("medium");
                void run(
                  "reminder",
                  () =>
                    updateTrip(groupId, trip.id, {
                      inactivity_reminder_days: reminderDays,
                    }),
                  (updated) => {
                    setReminderOpen(false);
                    onTripUpdated(updated, "Напоминание обновлено.");
                  },
                );
              }}
            >
              {busy === "reminder" ? "Сохранение…" : "Сохранить"}
            </button>
          </div>
        </BottomSheet>
      )}

      {editor && editingMember && isAdmin && (() => {
        const quickParsed = parsePersonsX100(editor.quickPersons);
        const quickChanged =
          !editor.periodsTouched &&
          editor.quickPersons.trim() !== editor.initialQuickPersons.trim();
        const nameChanged =
          editor.name.trim() !== editingMember.display_name;
        const canSave =
          editor.name.trim().length > 0 &&
          (nameChanged || quickChanged || editor.periodsTouched) &&
          (!quickChanged || quickParsed.ok);

        return (
          <BottomSheet
            title={editingMember.display_name}
            subtitle="Редактирование семьи"
            busy={busy === "member"}
            onClose={() => {
              setEditor(null);
              clearError("member");
            }}
          >
            <form
              class="stack"
              noValidate
              onSubmit={(event) => {
                event.preventDefault();
                saveMember(editingMember);
              }}
            >
              <fieldset class="stack" disabled={busy === "member"}>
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

                    {editor.quickPersons.trim().length > 0 &&
                      !quickParsed.ok && (
                        <span class="field-error">{quickParsed.error}</span>
                      )}

                    {quickChanged &&
                      quickParsed.ok &&
                      editor.hasActivePeriod && (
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

                    {quickChanged &&
                      quickParsed.ok &&
                      !editor.hasActivePeriod && (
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
                    onClick={() => toggleAdvancedPeriods(editingMember)}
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
                                  <span class="field-error">
                                    {parsed.error}
                                  </span>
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
                                  onClick={() =>
                                    changePeriod(period.key, { end: "" })
                                  }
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

                {error?.action === "member" && (
                  <div class="alert-error" role="alert">
                    {error.message}
                  </div>
                )}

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
                    disabled={!canSave || busy === "member"}
                  >
                    {busy === "member" ? "Сохранение…" : "Сохранить"}
                  </button>
                </div>
              </fieldset>
            </form>
          </BottomSheet>
        );
      })()}
    </main>
  );
}

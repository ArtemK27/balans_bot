import { useEffect, useMemo, useRef, useState } from "preact/hooks";

import { ApiError, createExpense, updateExpense } from "../api";
import { hapticImpact, hapticNotification } from "../telegram";
import type {
  CreateExpenseRequest,
  ExpenseDTO,
  ExpenseShareInputDTO,
  MemberDTO,
  SplitMode,
  TripDetailResponse,
  UpdateExpenseRequest,
} from "../types";
import {
  activeWeightsAt,
  allocateByWeights,
  dateTimeLocalToTimestamp,
  formatPersons,
  formatPersonsLabel,
  formatRubles,
  formatTimestamp,
  generateUuid,
  kopecksToInput,
  parseAmountKopecks,
  parsePersonsX100,
  timestampToDateTimeLocal,
} from "../utils/money";

export interface ExpenseFormScreenProps {
  groupId: number;
  viewerUserId: number;
  tripDetail: TripDetailResponse;
  editingExpense: ExpenseDTO | null;
  onSaved: (updated: TripDetailResponse, message: string) => void;
  onReloadTrip: () => Promise<void>;
  onCancel: () => void;
  onDirtyChange: (dirty: boolean) => void;
  onBusyChange?: (busy: boolean) => void;
  onToast: (msg: string) => void;
}

type SelectedMode = "family" | "equal" | "saved";
type EntryKind = "expense" | "refund";

interface ExpenseFormData {
  kind: EntryKind;
  amount: string;
  description: string;
  dateTime: string;
  originalTimestamp: number;
  payerId: number | null;
  mode: SplitMode;
  selectedMode: SelectedMode;
  selectedIds: number[];
  customWeights: Record<number, string>;
  exactAmounts: Record<number, string>;
  needsReview: boolean;
  idempotency_key: string;
}

interface StoredDraft {
  schema: 2;
  timezone: string;
  viewerUserId: number;
  form: ExpenseFormData;
  pendingRequest: CreateExpenseRequest | null;
}

interface InitialState {
  initial: ExpenseFormData;
  form: ExpenseFormData;
  pendingRequest: CreateExpenseRequest | null;
  restored: boolean;
  storageError: boolean;
}

interface Distribution {
  weights: Record<number, number>;
  allocations: Record<number, number>;
  shares: ExpenseShareInputDTO[];
  errors: Record<number, string>;
  error: string | null;
  exactTotal: number;
}

const MODES: ReadonlyArray<{ value: SplitMode; label: string }> = [
  { value: "by_family_auto", label: "На всех" },
  { value: "selected", label: "Выбранные" },
  { value: "custom_weights", label: "Свои доли" },
  { value: "exact_amounts", label: "Точные суммы" },
];

function getDraftKey(
  groupId: number,
  tripId: number,
  viewerUserId: number,
): string {
  return `balans_draft_g_${groupId}_t_${tripId}_u_${viewerUserId}`;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isStringMap(value: unknown): value is Record<number, string> {
  return (
    isRecord(value) &&
    Object.entries(value).every(
      ([key, item]) => /^\d+$/.test(key) && typeof item === "string",
    )
  );
}

function isSplitMode(value: unknown): value is SplitMode {
  return MODES.some((mode) => mode.value === value);
}

function isValidForm(value: unknown): value is ExpenseFormData {
  if (!isRecord(value)) {
    return false;
  }

  return (
    (value.kind === undefined ||
      value.kind === "expense" ||
      value.kind === "refund") &&
    typeof value.amount === "string" &&
    typeof value.description === "string" &&
    typeof value.dateTime === "string" &&
    typeof value.originalTimestamp === "number" &&
    Number.isSafeInteger(value.originalTimestamp) &&
    Math.abs(value.originalTimestamp) <= 8_640_000_000_000 &&
    (value.payerId === null || Number.isSafeInteger(value.payerId)) &&
    isSplitMode(value.mode) &&
    (value.selectedMode === "family" ||
      value.selectedMode === "equal" ||
      value.selectedMode === "saved") &&
    Array.isArray(value.selectedIds) &&
    value.selectedIds.every((id: unknown) => Number.isSafeInteger(id)) &&
    isStringMap(value.customWeights) &&
    isStringMap(value.exactAmounts) &&
    (value.needsReview === undefined || typeof value.needsReview === "boolean") &&
    typeof value.idempotency_key === "string" &&
    /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(
      value.idempotency_key,
    )
  );
}

function isPendingRequest(
  value: unknown,
  key: string,
): value is CreateExpenseRequest {
  if (!isRecord(value)) {
    return false;
  }

  return (
    value.idempotency_key === key &&
    Number.isSafeInteger(value.payer_member_id) &&
    typeof value.amount_kopecks === "number" &&
    Number.isSafeInteger(value.amount_kopecks) &&
    value.amount_kopecks !== 0 &&
    typeof value.description === "string" &&
    (value.needs_review === undefined ||
      typeof value.needs_review === "boolean") &&
    Number.isSafeInteger(value.spent_at) &&
    isSplitMode(value.split_mode) &&
    Array.isArray(value.shares) &&
    value.shares.every(
      (share: unknown) =>
        isRecord(share) &&
        Number.isSafeInteger(share.member_id) &&
        (share.weight_x100 == null ||
          Number.isSafeInteger(share.weight_x100)) &&
        (share.amount_kopecks == null ||
          Number.isSafeInteger(share.amount_kopecks)),
    )
  );
}

function lastWeight(member: MemberDTO): number {
  const latest = member.periods.reduce<MemberDTO["periods"][number] | null>(
    (current, period) =>
      current === null || period.start_at > current.start_at
        ? period
        : current,
    null,
  );

  return latest?.persons_x100 ?? member.current_persons_x100 ?? 100;
}

function buildForm(
  detail: TripDetailResponse,
  expense: ExpenseDTO | null,
): ExpenseFormData {
  const timestamp = expense?.spent_at ?? Math.floor(Date.now() / 1000);
  const selectedIds: number[] = [];
  const customWeights: Record<number, string> = {};
  const exactAmounts: Record<number, string> = {};

  if (expense) {
    for (const share of expense.shares) {
      if (share.weight_x100 !== null && share.weight_x100 > 0) {
        selectedIds.push(share.member_id);
        customWeights[share.member_id] = formatPersons(share.weight_x100);
      }

      if (share.amount_kopecks !== null) {
        exactAmounts[share.member_id] = kopecksToInput(
          Math.abs(share.amount_kopecks),
        );
      }
    }
  }

  let selectedMode: SelectedMode = "family";

  if (expense?.split_mode === "selected") {
    selectedMode = expense.shares.every((share) => share.weight_x100 === 100)
      ? "equal"
      : "saved";
  }

  return {
    kind: expense && expense.amount_kopecks < 0 ? "refund" : "expense",
    amount: expense ? kopecksToInput(Math.abs(expense.amount_kopecks)) : "",
    description: expense?.description ?? "",
    dateTime: timestampToDateTimeLocal(timestamp, detail.trip.timezone),
    originalTimestamp: timestamp,
    payerId: expense?.payer_member_id ?? detail.viewer_member_id,
    mode: expense?.split_mode ?? "by_family_auto",
    selectedMode,
    selectedIds,
    customWeights,
    exactAmounts,
    needsReview: expense?.needs_review ?? false,
    idempotency_key: expense ? "" : generateUuid(),
  };
}

function loadInitialState(props: ExpenseFormScreenProps): InitialState {
  const { groupId, viewerUserId, tripDetail, editingExpense } = props;
  const initial = buildForm(tripDetail, editingExpense);

  const state: InitialState = {
    initial,
    form: initial,
    pendingRequest: null,
    restored: false,
    storageError: false,
  };

  if (editingExpense) {
    return state;
  }

  try {
    const raw = localStorage.getItem(
      getDraftKey(groupId, tripDetail.trip.id, viewerUserId),
    );

    if (!raw) {
      return state;
    }

    const draft: unknown = JSON.parse(raw);

    if (
      !isRecord(draft) ||
      draft.schema !== 2 ||
      typeof draft.timezone !== "string" ||
      draft.viewerUserId !== viewerUserId ||
      !isValidForm(draft.form)
    ) {
      return state;
    }

    const form: ExpenseFormData = {
      ...draft.form,
      kind: draft.form.kind === "refund" ? "refund" : "expense",
      needsReview: Boolean(draft.form.needsReview),
    };

    if (draft.timezone !== tripDetail.trip.timezone) {
      const timestamp = resolveTimestamp(form, draft.timezone);

      if (timestamp === null) {
        return state;
      }

      form.originalTimestamp = timestamp;
      form.dateTime = timestampToDateTimeLocal(
        timestamp,
        tripDetail.trip.timezone,
      );
    }

    if (
      draft.pendingRequest !== null &&
      !isPendingRequest(draft.pendingRequest, form.idempotency_key)
    ) {
      return state;
    }

    return {
      ...state,
      form,
      pendingRequest: draft.pendingRequest,
      restored: true,
    };
  } catch {
    return { ...state, storageError: true };
  }
}

function resolveTimestamp(
  form: ExpenseFormData,
  timezone: string,
): number | null {
  if (
    form.dateTime ===
    timestampToDateTimeLocal(form.originalTimestamp, timezone)
  ) {
    return form.originalTimestamp;
  }

  return dateTimeLocalToTimestamp(form.dateTime, timezone);
}

function calculateDistribution(
  form: ExpenseFormData,
  members: MemberDTO[],
  active: Record<number, number>,
  amount: number | null,
  expense: ExpenseDTO | null,
): Distribution {
  const weights: Record<number, number> = {};
  const shares: ExpenseShareInputDTO[] = [];
  const errors: Record<number, string> = {};
  let allocations: Record<number, number> = {};
  let error: string | null = null;
  let exactTotal = 0;
  const sign = form.kind === "refund" ? -1 : 1;

  if (form.mode === "by_family_auto") {
    Object.assign(weights, active);

    if (Object.keys(weights).length === 0) {
      error = "На выбранную дату нет активных семей. Измените дату или способ распределения.";
    }
  } else if (form.mode === "selected") {
    const selected = new Set(form.selectedIds);
    const savedWeights = new Map(
      expense?.shares.map((share) => [
        share.member_id,
        share.weight_x100,
      ] as const),
    );

    for (const member of members) {
      if (!selected.has(member.id)) {
        continue;
      }

      const familyWeight = active[member.id] ?? lastWeight(member);

      const weight =
        form.selectedMode === "equal"
          ? 100
          : form.selectedMode === "saved"
            ? savedWeights.get(member.id) ?? familyWeight
            : familyWeight;

      if (weight > 0) {
        weights[member.id] = weight;
        shares.push({ member_id: member.id, weight_x100: weight });
      }
    }

    if (shares.length === 0) {
      error = "Выберите хотя бы одну семью.";
    } else if (shares.length !== selected.size) {
      error = "Состав поездки изменился. Проверьте выбранные семьи.";
    }
  } else {
    const exact = form.mode === "exact_amounts";

    for (const member of members) {
      const raw = (
        (exact ? form.exactAmounts : form.customWeights)[member.id] ?? ""
      ).trim();

      if (!raw || /^0+(?:[.,]0{1,2})?$/.test(raw)) {
        continue;
      }

      const parsed = exact ? parseAmountKopecks(raw) : parsePersonsX100(raw);

      if (!parsed.ok) {
        errors[member.id] = parsed.error;
        continue;
      }

      if (exact) {
        exactTotal += parsed.value;
        allocations[member.id] = parsed.value * sign;
        shares.push({
          member_id: member.id,
          amount_kopecks: parsed.value * sign,
        });
      } else {
        weights[member.id] = parsed.value;
        shares.push({
          member_id: member.id,
          weight_x100: parsed.value,
        });
      }
    }

    if (Object.keys(errors).length > 0) {
      error = "Исправьте отмеченные значения.";
    } else if (shares.length === 0) {
      error = exact
        ? "Укажите сумму хотя бы для одной семьи."
        : "Укажите хотя бы одну положительную долю.";
    } else if (exact && amount !== null && exactTotal !== amount) {
      error = "Сумма по семьям должна совпадать с суммой траты.";
    }
  }

  if (
    form.mode !== "exact_amounts" &&
    amount !== null &&
    !error &&
    Object.keys(weights).length > 0
  ) {
    try {
      allocations = allocateByWeights(amount * sign, weights, expense?.id ?? 0);
    } catch (reason: unknown) {
      error = reason instanceof Error
        ? reason.message
        : "Не удалось рассчитать распределение.";
    }
  }

  return { weights, allocations, shares, errors, error, exactTotal };
}

function errorMessage(reason: unknown): string {
  return reason instanceof Error
    ? reason.message
    : "Не удалось выполнить запрос. Попробуйте ещё раз.";
}

export function ExpenseFormScreen(props: ExpenseFormScreenProps) {
  const { groupId, tripDetail, editingExpense } = props;

  return (
    <ExpenseEditor
      key={`${groupId}:${tripDetail.trip.id}:${editingExpense?.id ?? "new"}`}
      {...props}
    />
  );
}

function calculatePendingPreview(
  pending: CreateExpenseRequest,
  active: Record<number, number>,
): Distribution {
  const weights: Record<number, number> = {};
  const allocations: Record<number, number> = {};
  const shares = pending.shares ?? [];
  let exactTotal = 0;

  if (pending.split_mode === "by_family_auto") {
    Object.assign(weights, active);
    if (Object.keys(weights).length > 0) {
      Object.assign(
        allocations,
        allocateByWeights(pending.amount_kopecks, weights, 0),
      );
    }
  } else if (pending.split_mode === "exact_amounts") {
    for (const share of shares) {
      if (share.amount_kopecks != null && share.amount_kopecks !== 0) {
        allocations[share.member_id] = share.amount_kopecks;
        exactTotal += Math.abs(share.amount_kopecks);
      }
    }
  } else {
    for (const share of shares) {
      if (share.weight_x100 != null && share.weight_x100 > 0) {
        weights[share.member_id] = share.weight_x100;
      }
    }
    if (Object.keys(weights).length > 0) {
      Object.assign(
        allocations,
        allocateByWeights(pending.amount_kopecks, weights, 0),
      );
    }
  }

  return {
    weights,
    allocations,
    shares,
    errors: {},
    error: null,
    exactTotal,
  };
}

function ExpenseEditor(props: ExpenseFormScreenProps) {
  const {
    groupId,
    viewerUserId,
    tripDetail,
    editingExpense,
    onSaved,
    onReloadTrip,
    onCancel,
    onDirtyChange,
    onBusyChange,
    onToast,
  } = props;

  const { trip, members, viewer_member_id: viewerId } = tripDetail;
  const draftKey = getDraftKey(groupId, trip.id, viewerUserId);

  const [state] = useState(() => loadInitialState(props));
  const [initial, setInitial] = useState(state.initial);
  const [form, setForm] = useState(state.form);
  const [baseExpense, setBaseExpense] = useState(editingExpense);
  const [restored, setRestored] = useState(state.restored);
  const [pending, setPending] = useState(state.pendingRequest);
  const [storageError, setStorageError] = useState(state.storageError);
  const [busy, setBusy] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [awaitingReload, setAwaitingReload] = useState(false);
  const [serverError, setServerError] = useState("");
  const [confirmReset, setConfirmReset] = useState(false);
  const [submitAttempted, setSubmitAttempted] = useState(false);
  const [saved, setSaved] = useState(false);
  const [showDateField, setShowDateField] = useState(false);

  const amountInputRef = useRef<HTMLInputElement>(null);
  const selectAllRef = useRef<HTMLInputElement>(null);
  const autoAmountSynced = useRef(false);
  const lock = useRef(false);
  const mounted = useRef(true);
  const completed = useRef(false);
  const dirtyCallback = useRef(onDirtyChange);
  dirtyCallback.current = onDirtyChange;
  const busyCallback = useRef(onBusyChange);
  busyCallback.current = onBusyChange;

  const dirty =
    !saved &&
    (pending !== null || restored || JSON.stringify(form) !== JSON.stringify(initial));

  const hasEnteredData =
    !saved &&
    (baseExpense
      ? dirty
      : pending !== null ||
        restored ||
        form.kind !== initial.kind ||
        form.amount.trim().length > 0 ||
        form.description.trim().length > 0 ||
        form.selectedIds.length > 0 ||
        Object.values(form.customWeights).some((value) => value.trim().length > 0) ||
        Object.values(form.exactAmounts).some((value) => value.trim().length > 0) ||
        form.needsReview ||
        form.dateTime !== initial.dateTime ||
        form.payerId !== initial.payerId);

  useEffect(() => {
    mounted.current = true;

    return () => {
      mounted.current = false;
      dirtyCallback.current(false);
      busyCallback.current?.(false);
    };
  }, []);

  useEffect(() => {
    if (!baseExpense && !pending && !conflict && trip.status === "active") {
      amountInputRef.current?.focus({ preventScroll: true });
    }
  }, []);

  useEffect(() => {
    dirtyCallback.current(dirty);
  }, [dirty]);

  useEffect(() => {
    busyCallback.current?.(busy);
  }, [busy]);

  function storeDraft(
    data: ExpenseFormData,
    request: CreateExpenseRequest | null,
  ): void {
    if (baseExpense || completed.current) {
      return;
    }

    const draft: StoredDraft = {
      schema: 2,
      timezone: trip.timezone,
      viewerUserId,
      form: data,
      pendingRequest: request,
    };

    try {
      localStorage.setItem(draftKey, JSON.stringify(draft));
      setStorageError(false);
    } catch {
      setStorageError(true);
    }
  }

  function removeDraft(key: string): void {
    try {
      const raw = localStorage.getItem(draftKey);

      if (raw) {
        const previous: unknown = JSON.parse(raw);

        if (
          isRecord(previous) &&
          isRecord(previous.form) &&
          previous.form.idempotency_key !== key
        ) {
          return;
        }
      }

      localStorage.removeItem(draftKey);
      if (mounted.current) {
        setStorageError(false);
      }
    } catch {
      if (mounted.current) {
        setStorageError(true);
      }
    }
  }

  useEffect(() => {
    if (baseExpense || completed.current || !dirty) {
      return;
    }

    storeDraft(form, pending);
  }, [form, pending, dirty, baseExpense, draftKey]);

  useEffect(() => {
    if (!awaitingReload || !baseExpense) {
      return;
    }

    const latest = tripDetail.expenses.find(
      (expense) => expense.id === baseExpense.id,
    );

    if (!latest) {
      setServerError("Трата удалена или больше недоступна.");
      setAwaitingReload(false);
      return;
    }

    if (latest.version === baseExpense.version) {
      return;
    }

    const next = buildForm(tripDetail, latest);

    setBaseExpense(latest);
    setInitial(next);
    setForm(next);
    setConflict(false);
    setAwaitingReload(false);
    setServerError("");
    onToast("Загружена актуальная версия траты.");
  }, [awaitingReload, tripDetail, baseExpense, onToast]);

  function change(patch: Partial<ExpenseFormData>): void {
    if (lock.current || pending || completed.current) {
      return;
    }

    const next = { ...form, ...patch };

    setForm(next);
    setServerError("");
    setConfirmReset(false);

    if (!baseExpense) {
      if (!restored && JSON.stringify(next) === JSON.stringify(initial)) {
        removeDraft(form.idempotency_key);
      } else {
        storeDraft(next, null);
      }
    }
  }

  const parsedAmount = useMemo(
    () => parseAmountKopecks(form.amount),
    [form.amount],
  );

  const amount = parsedAmount.ok ? parsedAmount.value : null;

  const spentAt = useMemo(
    () => resolveTimestamp(form, trip.timezone),
    [form.dateTime, form.originalTimestamp, trip.timezone],
  );

  const activeResult = useMemo(() => {
    if (spentAt === null) {
      return { weights: {} as Record<number, number>, error: "" };
    }

    try {
      return { weights: activeWeightsAt(members, spentAt), error: "" };
    } catch (reason: unknown) {
      return {
        weights: {} as Record<number, number>,
        error: errorMessage(reason),
      };
    }
  }, [members, spentAt]);

  const distribution = useMemo(
    () =>
      pending
        ? calculatePendingPreview(pending, activeResult.weights)
        : calculateDistribution(
            form,
            members,
            activeResult.weights,
            amount,
            baseExpense,
          ),
    [pending, form, members, activeResult, amount, baseExpense],
  );

  const payer = members.find((member) => member.id === form.payerId);
  const exact = form.mode === "exact_amounts";
  const remaining = amount === null ? null : amount - distribution.exactTotal;
  const exactHasKopecks =
    distribution.exactTotal % 100 !== 0 ||
    (amount !== null && amount % 100 !== 0);
  const exactOverflow = remaining !== null && remaining < 0;
  const hasExactErrors = Object.keys(distribution.errors).length > 0;
  const exactMatched =
    remaining === 0 && distribution.exactTotal > 0 && !hasExactErrors;
  const dateExpanded = showDateField || spentAt === null;
  const hasCustomDate =
    !!baseExpense || form.dateTime !== initial.dateTime;
  const dateSummary =
    hasCustomDate && spentAt !== null
      ? formatTimestamp(spentAt, trip.timezone)
      : "Сейчас";
  const hasPreview =
    Object.keys(distribution.allocations).length > 0 &&
    (pending !== null ||
      form.mode === "by_family_auto" ||
      form.mode === "selected");

  const selectedCount = useMemo(() => {
    const idSet = new Set(form.selectedIds);
    return members.reduce((acc, m) => acc + (idSet.has(m.id) ? 1 : 0), 0);
  }, [form.selectedIds, members]);
  const allMembersSelected = members.length > 0 && selectedCount === members.length;
  const someMembersSelected = selectedCount > 0 && selectedCount < members.length;

  useEffect(() => {
    if (selectAllRef.current) {
      selectAllRef.current.indeterminate = someMembersSelected;
    }
  }, [someMembersSelected, form.mode]);

  const editable =
    trip.status === "active" &&
    (!baseExpense ||
      (baseExpense.can_edit &&
        baseExpense.trip_id === trip.id &&
        editingExpense?.can_edit === true));

  const valid =
    editable &&
    amount !== null &&
    spentAt !== null &&
    payer !== undefined &&
    form.description.trim().length > 0 &&
    form.description.trim().length <= 300 &&
    !activeResult.error &&
    !distribution.error &&
    !conflict;

  const hardDisabled =
    busy ||
    saved ||
    !editable ||
    conflict ||
    (!pending && !!baseExpense && !dirty);

  const visuallyDisabled = hardDisabled || (!pending && !valid);

  function executeReset(): void {
    if (!baseExpense) {
      removeDraft(form.idempotency_key);
    }

    const next = buildForm(tripDetail, baseExpense);

    autoAmountSynced.current = false;
    setForm(next);
    setInitial(next);
    setRestored(false);
    setPending(null);
    setServerError("");
    setConfirmReset(false);
    setSubmitAttempted(false);
    dirtyCallback.current(false);
    hapticImpact("light");
    onToast(baseExpense ? "Изменения сброшены." : "Форма очищена.");
  }

  function reset(): void {
    if (lock.current) {
      return;
    }

    if (pending) {
      setConfirmReset(true);
      hapticImpact("medium");
      return;
    }

    executeReset();
  }

  async function reload(): Promise<void> {
    if (lock.current) {
      return;
    }

    lock.current = true;
    setBusy(true);
    setServerError("");

    try {
      await onReloadTrip();

      if (mounted.current) {
        setAwaitingReload(true);
      }
    } catch (reason: unknown) {
      if (mounted.current) {
        setServerError(errorMessage(reason));
      }
    } finally {
      lock.current = false;

      if (mounted.current) {
        setBusy(false);
      }
    }
  }

  async function save(): Promise<void> {
    if (lock.current || completed.current || !editable || conflict) {
      return;
    }

    if (!pending && !valid) {
      setSubmitAttempted(true);
      hapticNotification("warning");
      return;
    }

    if (!pending && (amount === null || spentAt === null || !payer)) {
      setSubmitAttempted(true);
      hapticNotification("warning");
      return;
    }

    hapticImpact("medium");
    lock.current = true;
    setBusy(true);
    setServerError("");
    setConfirmReset(false);

    let updated: TripDetailResponse;

    try {
      if (pending) {
        updated = await createExpense(groupId, trip.id, pending);
      } else {
        if (amount === null || spentAt === null || !payer) {
          return;
        }

        const sign = form.kind === "refund" ? -1 : 1;
        const common = {
          payer_member_id: payer.id,
          amount_kopecks: amount * sign,
          description: form.description.trim(),
          spent_at: spentAt,
          split_mode: form.mode,
          shares: distribution.shares,
          needs_review: form.needsReview,
        };

        if (baseExpense) {
          const payload: UpdateExpenseRequest = {
            ...common,
            expected_version: baseExpense.version,
          };

          updated = await updateExpense(
            groupId,
            trip.id,
            baseExpense.id,
            payload,
          );
        } else {
          const payload: CreateExpenseRequest = {
            ...common,
            idempotency_key: form.idempotency_key,
          };

          storeDraft(form, payload);
          setPending(payload);
          updated = await createExpense(groupId, trip.id, payload);
        }
      }

      completed.current = true;

      if (!baseExpense) {
        removeDraft(form.idempotency_key);
      }
    } catch (reason: unknown) {
      if (!mounted.current) {
        return;
      }

      if (reason instanceof ApiError) {
        if (baseExpense && reason.status === 409) {
          setConflict(true);
        } else {
          if (
            !baseExpense &&
            reason.status >= 400 &&
            reason.status < 500 &&
            reason.status !== 408
          ) {
            setPending(null);
            if (reason.status === 409) {
              const refreshedForm = {
                ...form,
                idempotency_key: generateUuid(),
              };
              setForm(refreshedForm);
              storeDraft(refreshedForm, null);
            } else {
              storeDraft(form, null);
            }
          }

          setServerError(reason.detail);
        }
      } else {
        setServerError(errorMessage(reason));
      }

      hapticNotification("error");
      return;
    } finally {
      lock.current = false;

      if (mounted.current) {
        setBusy(false);
      }
      busyCallback.current?.(false);
    }

    if (mounted.current) {
      setSaved(true);
      setPending(null);
    }
    dirtyCallback.current(false);
    hapticNotification("success");
    const isRefund = form.kind === "refund";
    onSaved(
      updated,
      baseExpense
        ? isRefund
          ? "Возврат изменён."
          : "Трата изменена."
        : isRefund
          ? "Возврат добавлен."
          : "Трата добавлена.",
    );
  }

  return (
    <section class="screen">
      <header class="screen-header">
        <div>
          <h1 class="page-title">
            {form.kind === "refund"
              ? baseExpense
                ? "Редактирование возврата"
                : "Новый возврат"
              : baseExpense
                ? "Редактирование траты"
                : "Новая трата"}
          </h1>
          <p class="page-subtitle">{trip.name}</p>
        </div>

        {hasEnteredData && !conflict && (
          <button
            type="button"
            class="btn btn-link header-clear-link"
            disabled={busy}
            onClick={reset}
          >
            Очистить
          </button>
        )}
      </header>

      {confirmReset && pending && (
        <div class="alert-warn stack-sm" role="alert">
          <p>
            Проверьте, не появилась ли трата в списке. После очистки повторная
            отправка получит новый идентификатор.
          </p>
          <div class="button-row">
            <button
              type="button"
              class="btn btn-secondary btn-sm"
              disabled={busy}
              onClick={() => {
                hapticImpact("light");
                setConfirmReset(false);
              }}
            >
              Отмена
            </button>
            <button
              type="button"
              class="btn btn-danger btn-sm"
              disabled={busy}
              onClick={executeReset}
            >
              Подтвердить очистку
            </button>
          </div>
        </div>
      )}

      {!editable && (
        <div class="alert-warn" role="alert">
          Поездка завершена или у вас нет прав на изменение этой траты.
        </div>
      )}

      {restored && !pending && (
        <div class="alert-info">Восстановлен несохранённый черновик.</div>
      )}

      {storageError && (
        <div class="alert-warn" role="alert">
          Не удалось сохранить черновик на устройстве. Не закрывайте форму
          до подтверждения сохранения.
        </div>
      )}

      {pending && !busy && (
        <div class="alert-warn stack-sm" role="alert">
          <strong>Сохранение не подтверждено</strong>
          <p>
            Сервер мог уже принять трату. Повторная отправка использует
            тот же идентификатор и исходные данные.
          </p>
          <p>Перед сбросом проверьте список трат.</p>
        </div>
      )}

      {conflict && (
        <div class="alert-warn stack-sm" role="alert">
          <strong>Трата уже изменена</strong>
          <p>
            Другой участник изменил или удалил эту трату. Обновление заменит
            ваши несохранённые правки актуальными данными.
          </p>
          <button
            type="button"
            class="btn btn-secondary"
            disabled={busy}
            onClick={() => void reload()}
          >
            {busy ? "Обновление…" : "Обновить данные"}
          </button>
        </div>
      )}

      <form
        class="expense-form"
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <fieldset
          class="stack"
          disabled={busy || !!pending || !editable || conflict || saved}
        >
          <div class="card stack">
            <div class="field">
              <div class="amount-field-head">
                <label class="field-label" htmlFor="expense-amount-input">
                  {form.kind === "refund" ? "Сумма возврата, ₽" : "Сумма, ₽"}
                </label>

                <button
                  type="button"
                  class={
                    form.kind === "refund"
                      ? "refund-toggle is-active"
                      : "refund-toggle"
                  }
                  aria-pressed={form.kind === "refund"}
                  onClick={() => {
                    hapticImpact("light");
                    change({
                      kind: form.kind === "refund" ? "expense" : "refund",
                    });
                  }}
                >
                  {form.kind === "refund" ? "− Возврат ×" : "− Возврат"}
                </button>
              </div>

              <div
                class={
                  form.kind === "refund"
                    ? "amount-input-wrap is-refund"
                    : "amount-input-wrap"
                }
              >
                {form.kind === "refund" && (
                  <span class="amount-minus-prefix" aria-hidden="true">
                    −
                  </span>
                )}
                <input
                  id="expense-amount-input"
                  ref={amountInputRef}
                  class="amount-input"
                  type="text"
                  inputMode="decimal"
                  autoComplete="off"
                  placeholder="0"
                  maxLength={4096}
                  value={form.amount}
                  aria-invalid={
                    !parsedAmount.ok && (form.amount.length > 0 || submitAttempted)
                  }
                  onInput={(event) => {
                    autoAmountSynced.current = false;
                    const raw = event.currentTarget.value;
                    const trimmedLeading = raw.trimStart();
                    if (
                      trimmedLeading.startsWith("-") ||
                      trimmedLeading.startsWith("\u2212")
                    ) {
                      change({
                        kind: "refund",
                        amount: trimmedLeading.slice(1).trimStart(),
                      });
                    } else {
                      change({ amount: raw });
                    }
                  }}
                />
              </div>
              {parsedAmount.ok && form.amount.includes("+") ? (
                <span class="text-small text-accent" aria-live="polite">
                  Итого:{" "}
                  {formatRubles(parsedAmount.value, {
                    exact: parsedAmount.value % 100 !== 0,
                  })}
                </span>
              ) : !parsedAmount.ok && (form.amount || submitAttempted) ? (
                <span class="field-error" aria-live="polite">
                  {parsedAmount.error}
                </span>
              ) : null}
            </div>

            <label class="field">
              <span>Описание</span>
              <input
                type="text"
                placeholder={
                  form.kind === "refund"
                    ? "Например, возврат залога за квартиру"
                    : "Например, продукты на ужин"
                }
                maxLength={300}
                value={form.description}
                aria-invalid={
                  !form.description.trim() &&
                  (form.description.length > 0 || submitAttempted)
                }
                onInput={(event) =>
                  change({ description: event.currentTarget.value })
                }
              />
              {!form.description.trim() &&
                (form.description.length > 0 || submitAttempted) && (
                  <span class="field-error">Введите описание траты.</span>
                )}
            </label>

            <div class="field">
              <span class="field-label">
                {form.kind === "refund" ? "Кто получил возврат" : "Кто оплатил"}
              </span>
              <div
                class="payer-chips"
                role="group"
                aria-label={
                  form.kind === "refund" ? "Кто получил возврат" : "Кто оплатил"
                }
              >
                {members.map((member) => (
                  <button
                    key={member.id}
                    type="button"
                    class="chip"
                    aria-pressed={form.payerId === member.id}
                    onClick={() => {
                      hapticImpact("light");
                      change({ payerId: member.id });
                    }}
                  >
                    {member.display_name}
                    {member.id === viewerId ? " (вы)" : ""}
                    {!member.is_active ? " · вышел" : ""}
                  </button>
                ))}
              </div>

              {!payer && (members.length === 0 || submitAttempted) && (
                <span class="field-error">
                  {members.length === 0
                    ? "Сначала добавьте участников поездки."
                    : form.kind === "refund"
                      ? "Выберите, кто получил возврат."
                      : "Выберите, кто оплатил трату."}
                </span>
              )}
            </div>

            <div class="inline-divider">
              {dateExpanded ? (
                <div class="field">
                  <div class="time-inline-row">
                    <span class="field-label">
                      Время <small class="muted">· {trip.timezone}</small>
                    </span>
                    {spentAt !== null && (
                      <button
                        type="button"
                        class="btn btn-link btn-sm"
                        onClick={() => setShowDateField(false)}
                      >
                        Готово
                      </button>
                    )}
                  </div>
                  <input
                    type="datetime-local"
                    aria-label={`Дата и время (${trip.timezone})`}
                    value={form.dateTime}
                    aria-invalid={spentAt === null}
                    onInput={(event) =>
                      change({ dateTime: event.currentTarget.value })
                    }
                  />
                  {spentAt === null && (
                    <span class="field-error">
                      Проверьте дату и время в часовом поясе поездки.
                    </span>
                  )}
                </div>
              ) : (
                <div class="time-inline-row">
                  <span class="time-inline-label">
                    Время · <strong>{dateSummary}</strong>
                  </span>
                  <button
                    type="button"
                    class="btn btn-link btn-sm"
                    onClick={() => setShowDateField(true)}
                  >
                    Изменить
                  </button>
                </div>
              )}
            </div>

            <div class="inline-divider">
              <label class="toggle-row">
                <span class="toggle-text">
                  <span class="toggle-label">Требует уточнения</span>
                  <span class="toggle-hint">
                    Пометить, чтобы вернуться к сумме или долям позже
                  </span>
                </span>
                <input
                  type="checkbox"
                  role="switch"
                  class="switch-input"
                  checked={form.needsReview}
                  onChange={(event) => {
                    hapticImpact("light");
                    change({ needsReview: event.currentTarget.checked });
                  }}
                />
              </label>
            </div>
          </div>

          <div class="card stack">
            <h2 class="card-title">Как разделить</h2>

            <div class="segmented segmented-wrap" role="group" aria-label="Распределение">
              {MODES.map((mode) => (
                <button
                  key={mode.value}
                  type="button"
                  aria-pressed={form.mode === mode.value}
                  onClick={() => {
                    hapticImpact("light");
                    setSubmitAttempted(false);
                    change({ mode: mode.value });
                  }}
                >
                  {mode.label}
                </button>
              ))}
            </div>

            {form.mode === "by_family_auto" && !hasPreview && (
              <p class="hint">
                Разделится по числу человек в активных семьях ({Object.keys(activeResult.weights).length}).
              </p>
            )}

            {form.mode === "selected" && (
              <>
                <div class="chips" role="group" aria-label="Размер долей">
                  <button
                    type="button"
                    class="chip"
                    aria-pressed={form.selectedMode === "family"}
                    onClick={() => {
                      hapticImpact("light");
                      change({ selectedMode: "family" });
                    }}
                  >
                    По размеру семьи
                  </button>
                  <button
                    type="button"
                    class="chip"
                    aria-pressed={form.selectedMode === "equal"}
                    onClick={() => {
                      hapticImpact("light");
                      change({ selectedMode: "equal" });
                    }}
                  >
                    Поровну 1:1
                  </button>
                  {baseExpense?.split_mode === "selected" && (
                    <button
                      type="button"
                      class="chip"
                      aria-pressed={form.selectedMode === "saved"}
                      onClick={() => {
                        hapticImpact("light");
                        change({ selectedMode: "saved" });
                      }}
                    >
                      Сохранённые доли
                    </button>
                  )}
                </div>

                <div class="checkbox-list">
                  {members.length > 0 && (
                    <label class="checkbox-row checkbox-row-all">
                      <input
                        ref={selectAllRef}
                        type="checkbox"
                        checked={allMembersSelected}
                        onChange={() => {
                          hapticImpact("light");
                          change({
                            selectedIds: allMembersSelected
                              ? []
                              : members.map((member) => member.id),
                          });
                        }}
                      />
                      <span class="grow">Выбрать все</span>
                      {selectedCount > 0 && (
                        <span class="muted text-small nowrap-chunk">
                          {selectedCount} из {members.length}
                        </span>
                      )}
                    </label>
                  )}

                  {members.map((member) => {
                    const checked = form.selectedIds.includes(member.id);
                    const weight = distribution.weights[member.id] ??
                      (form.selectedMode === "equal"
                        ? 100
                        : activeResult.weights[member.id] ?? lastWeight(member));

                    return (
                      <label key={member.id} class="checkbox-row">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(event) => {
                            hapticImpact("light");
                            const ids = new Set(form.selectedIds);

                            if (event.currentTarget.checked) {
                              ids.add(member.id);
                            } else {
                              ids.delete(member.id);
                            }

                            change({ selectedIds: Array.from(ids) });
                          }}
                        />
                        <span class="grow">
                          {member.display_name}
                          {activeResult.weights[member.id] === undefined
                            ? " · вне периода"
                            : ""}
                        </span>
                        <span class="muted text-small nowrap-chunk">
                          {form.selectedMode === "equal"
                            ? "1 доля"
                            : formatPersonsLabel(weight)}
                        </span>
                      </label>
                    );
                  })}
                </div>
              </>
            )}

            {(form.mode === "custom_weights" || exact) && (
              <>
                <p class="hint">
                  {exact
                    ? "Укажите суммы в рублях. Пустое поле или 0 исключает семью."
                    : "Введите доли, например 1 или 2,5. Пустое поле или 0 исключает семью."}
                </p>

                <div>
                  {members.map((member) => {
                    const values = exact ? form.exactAmounts : form.customWeights;
                    const issue = distribution.errors[member.id];
                    const weightedAlloc = !exact
                      ? distribution.allocations[member.id]
                      : undefined;

                    return (
                      <div key={member.id} class="share-item">
                        <label
                          class={
                            exact
                              ? "share-row"
                              : "share-row share-row-weighted"
                          }
                        >
                          <span class="share-name">{member.display_name}</span>
                          <input
                            type="text"
                            inputMode="decimal"
                            autoComplete="off"
                            placeholder={exact ? "0 ₽" : "0"}
                            maxLength={4096}
                            value={values[member.id] ?? ""}
                            aria-invalid={!!issue}
                            onInput={(event) => {
                              const next = {
                                ...values,
                                [member.id]: event.currentTarget.value,
                              };

                              if (exact) {
                                const topEmptyOrZero =
                                  !form.amount.trim() ||
                                  /^0+(?:[.,]0{1,2})?$/.test(form.amount.trim());
                                const shouldSync =
                                  autoAmountSynced.current || topEmptyOrZero;

                                if (shouldSync) {
                                  let total = 0;

                                  for (const item of members) {
                                    const raw = (next[item.id] ?? "").trim();
                                    if (!raw || /^0+(?:[.,]0{1,2})?$/.test(raw)) {
                                      continue;
                                    }
                                    const parsed = parseAmountKopecks(raw);
                                    if (parsed.ok) {
                                      total += parsed.value;
                                    }
                                  }

                                  if (total > 0) {
                                    autoAmountSynced.current = true;
                                    change({
                                      exactAmounts: next,
                                      amount: kopecksToInput(total),
                                    });
                                  } else if (autoAmountSynced.current) {
                                    autoAmountSynced.current = false;
                                    change({ exactAmounts: next, amount: "" });
                                  } else {
                                    change({ exactAmounts: next });
                                  }
                                } else {
                                  change({ exactAmounts: next });
                                }
                              } else {
                                change({ customWeights: next });
                              }
                            }}
                          />
                          {!exact && (
                            <span
                              class={
                                weightedAlloc != null && weightedAlloc !== 0
                                  ? "share-calc active"
                                  : "share-calc"
                              }
                              aria-live="polite"
                            >
                              {weightedAlloc != null && weightedAlloc !== 0
                                ? `= ${formatRubles(weightedAlloc)}`
                                : "—"}
                            </span>
                          )}
                        </label>
                        {issue && <p class="field-error">{issue}</p>}
                      </div>
                    );
                  })}
                </div>

                {exact && (
                  <div
                    class={
                      exactOverflow
                        ? "exact-summary is-overflow"
                        : exactMatched
                          ? "exact-summary is-valid"
                          : "exact-summary"
                    }
                    aria-live="polite"
                  >
                    {amount !== null && remaining !== null ? (
                      <>
                        Распределено{" "}
                        <strong>
                          {formatRubles(distribution.exactTotal, {
                            withCurrency: false,
                            exact: exactHasKopecks,
                          })}
                        </strong>{" "}
                        из{" "}
                        <strong>
                          {formatRubles(amount, { exact: exactHasKopecks })}
                        </strong>
                        {remaining > 0 ? (
                          <>
                            {" "}· осталось{" "}
                            <strong>
                              {formatRubles(remaining, {
                                exact: exactHasKopecks,
                              })}
                            </strong>
                          </>
                        ) : remaining === 0 && !hasExactErrors ? (
                          <> · сходится</>
                        ) : remaining < 0 ? (
                          <>
                            {" "}· превышение{" "}
                            <strong>
                              {formatRubles(Math.abs(remaining), {
                                exact: exactHasKopecks,
                              })}
                            </strong>
                          </>
                        ) : null}
                      </>
                    ) : (
                      <>
                        Распределено{" "}
                        <strong>
                          {formatRubles(distribution.exactTotal, {
                            exact: exactHasKopecks,
                          })}
                        </strong>
                      </>
                    )}
                  </div>
                )}
              </>
            )}

            {activeResult.error && (
              <div class="alert-error" role="alert">{activeResult.error}</div>
            )}

            {distribution.error &&
              spentAt !== null &&
              (submitAttempted ||
                form.mode === "by_family_auto" ||
                Object.keys(distribution.errors).length > 0) && (
                <div class="alert-warn" role="alert">{distribution.error}</div>
              )}

            {hasPreview && (
              <div class="inline-preview" aria-live="polite">
                {members.map((member) => {
                  const allocation = distribution.allocations[member.id];

                  if (allocation === undefined) {
                    return null;
                  }

                  const isFamilyWeightMode =
                    form.mode === "by_family_auto" ||
                    (form.mode === "selected" && form.selectedMode === "family");

                  return (
                    <div key={member.id} class="preview-row">
                      <span>
                        {member.display_name}
                        {!exact && (
                          <small class="muted">
                            {" "}·{" "}
                            {isFamilyWeightMode
                              ? formatPersonsLabel(distribution.weights[member.id])
                              : formatPersons(distribution.weights[member.id])}
                          </small>
                        )}
                      </span>
                      <strong>{formatRubles(allocation)}</strong>
                    </div>
                  );
                })}

                <div class="preview-total">
                  <span>Итого</span>
                  <strong>
                    {formatRubles(
                      Object.values(distribution.allocations).reduce(
                        (sum, value) => sum + value,
                        0,
                      ),
                    )}
                  </strong>
                </div>

                {pending && pending.split_mode === "by_family_auto" && (
                  <p class="hint">
                    При повторе доли пересчитаются по периодам на дату траты.
                  </p>
                )}
              </div>
            )}
          </div>
        </fieldset>

        {serverError && (
          <div class="alert-error" role="alert">{serverError}</div>
        )}

        <div class="sticky-actions">
          <button
            type="button"
            class="btn btn-secondary"
            disabled={busy}
            onClick={() => {
              hapticImpact("light");
              onCancel();
            }}
          >
            Отмена
          </button>

          <button
            type="submit"
            class="btn btn-primary"
            disabled={hardDisabled}
            aria-disabled={visuallyDisabled ? "true" : undefined}
          >
            {busy
              ? "Сохранение…"
              : pending
                ? "Повторить отправку"
                : "Сохранить"}
          </button>
        </div>
      </form>
    </section>
  );
}

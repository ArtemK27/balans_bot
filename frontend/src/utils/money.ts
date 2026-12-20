import type { MemberDTO } from "../types";

export type ParseResult =
  | { ok: true; value: number }
  | { ok: false; error: string };

const MAX_AMOUNT_KOPECKS = 10_000_000_000n;
const MAX_PERSONS_X100 = 10_000n;
const HUNDRED = 100n;
const NBSP = "\u00A0";

const MAX_INPUT_LENGTH = 4096;
const MAX_FORMATTER_CACHE_SIZE = 32;

const formatterCache = new Map<string, Intl.DateTimeFormat>();

interface DateTimeParts {
  year: number;
  month: number;
  day: number;
  hour: number;
  minute: number;
  second: number;
}

function failure(error: string): ParseResult {
  return { ok: false, error };
}

function requireInteger(value: number, name: string): void {
  if (!Number.isSafeInteger(value)) {
    throw new RangeError(`${name} должно быть безопасным целым числом.`);
  }
}

/**
 * Разбирает десятичную запись без вычислений с дробными числами.
 * Пробелы внутри числа допускаются только между группами тысяч.
 */
function parseHundredths(raw: string): bigint | null {
  const match =
    /^(\d+|\d{1,3}(?:[ \u00A0\u202F]\d{3})+)(?:[.,](\d{1,2}))?$/.exec(
      raw.trim(),
    );

  if (!match) {
    return null;
  }

  const whole = match[1].replace(/[ \u00A0\u202F]/g, "");
  const fraction = (match[2] ?? "").padEnd(2, "0");

  return BigInt(whole) * HUNDRED + BigInt(fraction);
}

export function parseAmountKopecks(raw: string): ParseResult {
  if (raw.length > MAX_INPUT_LENGTH) {
    return failure("Слишком длинная запись суммы.");
  }

  const input = raw.trim();

  if (!input) {
    return failure("Введите сумму.");
  }

  const terms = input.split("+");
  let total = 0n;

  for (const term of terms) {
    const normalized = term
      .trim()
      .replace(/(?:₽|р\.?|руб\.?)$/iu, "")
      .trim();

    const value = parseHundredths(normalized);

    if (value === null) {
      return failure(
        "Введите сумму с точностью до копеек, например 1500,50 или 1200+350.",
      );
    }

    total += value;

    if (total > MAX_AMOUNT_KOPECKS) {
      return failure("Максимальная сумма — 100 000 000 ₽.");
    }
  }

  if (total <= 0n) {
    return failure("Сумма должна быть больше нуля.");
  }

  return { ok: true, value: Number(total) };
}

export function parsePersonsX100(raw: string): ParseResult {
  if (raw.length > MAX_INPUT_LENGTH) {
    return failure("Слишком длинная запись количества участников.");
  }

  const input = raw.trim();

  if (!input) {
    return failure("Введите количество участников.");
  }

  const value = parseHundredths(input);

  if (value === null) {
    return failure("Введите число с точностью до сотых, например 2,5.");
  }

  if (value <= 0n) {
    return failure("Количество участников должно быть больше нуля.");
  }

  if (value > MAX_PERSONS_X100) {
    return failure("Максимальное количество участников — 100.");
  }

  return { ok: true, value: Number(value) };
}

function splitHundredths(value: number): {
  negative: boolean;
  whole: string;
  fraction: string;
} {
  requireInteger(value, "Значение");

  const integer = BigInt(value);
  const absolute = integer < 0n ? -integer : integer;

  return {
    negative: integer < 0n,
    whole: (absolute / HUNDRED).toString(),
    fraction: (absolute % HUNDRED).toString().padStart(2, "0"),
  };
}

export function roundKopecksToRubles(kopecks: number): number {
  requireInteger(kopecks, "Значение");

  const integer = BigInt(kopecks);
  const negative = integer < 0n;
  const absolute = negative ? -integer : integer;
  const rounded = (absolute + 50n) / HUNDRED;

  return Number(negative ? -rounded : rounded);
}

export function formatRubles(
  kopecks: number,
  opts: { signed?: boolean; withCurrency?: boolean; exact?: boolean } = {},
): string {
  const { signed = false, withCurrency = true, exact = false } = opts;

  if (exact) {
    const { negative, whole, fraction } = splitHundredths(kopecks);

    const sign = negative ? "-" : signed && kopecks > 0 ? "+" : "";
    const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, NBSP);
    const decimals = fraction === "00" ? "" : `,${fraction}`;
    const currency = withCurrency ? `${NBSP}₽` : "";

    return `${sign}${grouped}${decimals}${currency}`;
  }

  requireInteger(kopecks, "Значение");

  const integer = BigInt(kopecks);
  const negative = integer < 0n;
  const absolute = negative ? -integer : integer;
  const rounded = (absolute + 50n) / HUNDRED;

  const sign = rounded === 0n ? "" : negative ? "-" : signed ? "+" : "";
  const grouped = rounded.toString().replace(/\B(?=(\d{3})+(?!\d))/g, NBSP);
  const currency = withCurrency ? `${NBSP}₽` : "";

  return `${sign}${grouped}${currency}`;
}

export function formatTransferCopy(kopecks: number): {
  clipboard: string;
  display: string;
} {
  const rounded = roundKopecksToRubles(kopecks);

  if (kopecks !== 0 && rounded === 0) {
    return {
      clipboard: kopecksToInput(kopecks),
      display: formatRubles(kopecks, { exact: true }),
    };
  }

  return {
    clipboard: String(rounded),
    display: formatRubles(kopecks),
  };
}

export function formatPersons(personsX100: number): string {
  const { negative, whole, fraction } = splitHundredths(personsX100);
  const decimals = fraction.replace(/0+$/, "");

  return `${negative ? "-" : ""}${whole}${decimals ? `,${decimals}` : ""}`;
}

export function formatPersonsLabel(personsX100: number): string {
  return `${formatPersons(personsX100)}${NBSP}чел.`;
}

export function kopecksToInput(kopecks: number): string {
  const { negative, whole, fraction } = splitHundredths(kopecks);

  return `${negative ? "-" : ""}${whole}${
    fraction === "00" ? "" : `.${fraction}`
  }`;
}

/**
 * Участие определяется на момент траты по полуинтервалу [start_at, end_at).
 * Текущий статус участника для исторических расчётов не используется.
 */
export function activeWeightsAt(
  members: MemberDTO[],
  spentAt: number,
): Record<number, number> {
  requireInteger(spentAt, "Время траты");

  const result: Record<number, number> = {};

  for (const member of members) {
    requireInteger(member.id, "Идентификатор участника");

    for (const period of member.periods) {
      if (
        period.start_at <= spentAt &&
        (period.end_at === null || spentAt < period.end_at)
      ) {
        if (Object.prototype.hasOwnProperty.call(result, member.id)) {
          throw new RangeError(
            `Пересекаются периоды участия для ${member.display_name}.`,
          );
        }

        requireInteger(period.persons_x100, "Количество участников");

        if (period.persons_x100 <= 0) {
          throw new RangeError(
            `Некорректная доля участника ${member.display_name}.`,
          );
        }

        result[member.id] = period.persons_x100;
      }
    }
  }

  return result;
}

interface WeightedMember {
  memberId: number;
  weight: bigint;
}

interface AllocationRemainder {
  memberId: number;
  remainder: bigint;
  rotation: bigint;
}

/**
 * Повторяет backend/calc.py::allocate_by_weights.
 *
 * При равных остатках приоритет определяется по
 * (member_id + expense_id) % N, затем по member_id.
 * N включает только участников с положительным весом.
 *
 * Для новой траты до получения серверного ID используется expenseId = 0.
 * При равных остатках итоговый расчёт сервера может отличаться на копейку.
 */
export function allocateByWeights(
  amountKopecks: number,
  weights: Record<number, number>,
  expenseId = 0,
): Record<number, number> {
  requireInteger(amountKopecks, "Сумма");
  requireInteger(expenseId, "Идентификатор траты");

  if (amountKopecks === 0) {
    throw new RangeError("Сумма не может быть равна нулю.");
  }

  const negative = amountKopecks < 0;
  const allocations: Record<number, number> = {};
  const positive: WeightedMember[] = [];
  let totalWeight = 0n;

  for (const [key, weight] of Object.entries(weights)) {
    const memberId = Number(key);

    requireInteger(memberId, "Идентификатор участника");
    requireInteger(weight, "Вес участника");

    if (String(memberId) !== key) {
      throw new RangeError("Некорректный идентификатор участника.");
    }

    if (weight < 0) {
      throw new RangeError("Вес участника не может быть отрицательным.");
    }

    if (weight === 0) {
      allocations[memberId] = 0;
      continue;
    }

    const integerWeight = BigInt(weight);

    positive.push({ memberId, weight: integerWeight });
    totalWeight += integerWeight;
  }

  if (totalWeight === 0n) {
    throw new RangeError("Сумма долей должна быть больше нуля.");
  }

  const signedAmount = BigInt(amountKopecks);
  const amount = negative ? -signedAmount : signedAmount;
  const count = BigInt(positive.length);
  const rotationId = BigInt(expenseId);
  const remainders: AllocationRemainder[] = [];

  let baseSum = 0n;

  for (const { memberId, weight } of positive) {
    const numerator = amount * weight;
    const base = numerator / totalWeight;
    const remainder = numerator % totalWeight;

    allocations[memberId] = Number(base);
    baseSum += base;

    // Положительный остаток соответствует семантике Python %.
    const rotation =
      (((BigInt(memberId) + rotationId) % count) + count) % count;

    remainders.push({ memberId, remainder, rotation });
  }

  const leftover = amount - baseSum;

  if (leftover < 0n || leftover >= count) {
    throw new RangeError("Нарушена целостность распределения суммы.");
  }

  if (leftover > 0n) {
    remainders.sort((a, b) => {
      if (a.remainder !== b.remainder) {
        return a.remainder > b.remainder ? -1 : 1;
      }

      if (a.rotation !== b.rotation) {
        return a.rotation < b.rotation ? -1 : 1;
      }

      if (a.memberId === b.memberId) {
        return 0;
      }

      return a.memberId < b.memberId ? -1 : 1;
    });

    const remaining = Number(leftover);

    for (let index = 0; index < remaining; index += 1) {
      const { memberId } = remainders[index];
      allocations[memberId] += 1;
    }
  }

  if (negative) {
    for (const key of Object.keys(allocations)) {
      const id = Number(key);
      if (allocations[id] !== 0) {
        allocations[id] = -allocations[id];
      }
    }
  }

  let allocated = 0n;

  for (const value of Object.values(allocations)) {
    allocated += BigInt(value);
  }

  if (allocated !== signedAmount) {
    throw new RangeError("Сумма распределённых долей не совпадает с тратой.");
  }

  return allocations;
}

function getDateTimeFormatter(timeZone: string): Intl.DateTimeFormat {
  const cached = formatterCache.get(timeZone);

  if (cached) {
    return cached;
  }

  const formatter = new Intl.DateTimeFormat("en-GB", {
    timeZone,
    calendar: "gregory",
    numberingSystem: "latn",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  });

  if (formatterCache.size >= MAX_FORMATTER_CACHE_SIZE) {
    const oldest = formatterCache.keys().next();

    if (!oldest.done) {
      formatterCache.delete(oldest.value);
    }
  }

  formatterCache.set(timeZone, formatter);

  return formatter;
}

function getDateTimeParts(
  timestampMs: number,
  timeZone: string,
): DateTimeParts {
  const formatter = getDateTimeFormatter(timeZone);
  const parts: DateTimeParts = {
    year: 0,
    month: 0,
    day: 0,
    hour: 0,
    minute: 0,
    second: 0,
  };

  for (const part of formatter.formatToParts(timestampMs)) {
    switch (part.type) {
      case "year":
      case "month":
      case "day":
      case "hour":
      case "minute":
      case "second":
        parts[part.type] = Number(part.value);
        break;
    }
  }

  // Защита от WebView, форматирующих полночь как 24:00.
  if (parts.hour === 24) {
    parts.hour = 0;
  }

  return parts;
}

function pad2(value: number): string {
  return String(value).padStart(2, "0");
}

function padYear(value: number): string {
  return String(value).padStart(4, "0");
}

function timestampMilliseconds(ts: number): number {
  requireInteger(ts, "Временная метка");

  const milliseconds = ts * 1000;

  if (
    !Number.isSafeInteger(milliseconds) ||
    !Number.isFinite(new Date(milliseconds).getTime())
  ) {
    throw new RangeError("Некорректная временная метка.");
  }

  return milliseconds;
}

export function formatTimestamp(ts: number, timeZone: string): string {
  const parts = getDateTimeParts(timestampMilliseconds(ts), timeZone);

  return (
    `${pad2(parts.day)}.${pad2(parts.month)}.${padYear(parts.year)} ` +
    `${pad2(parts.hour)}:${pad2(parts.minute)}`
  );
}

const MONTH_NAMES_GENITIVE = [
  "января",
  "февраля",
  "марта",
  "апреля",
  "мая",
  "июня",
  "июля",
  "августа",
  "сентября",
  "октября",
  "ноября",
  "декабря",
] as const;

export function formatDayKey(ts: number, timeZone: string): string {
  const parts = getDateTimeParts(timestampMilliseconds(ts), timeZone);

  return `${padYear(parts.year)}-${pad2(parts.month)}-${pad2(parts.day)}`;
}

export function formatDayLabel(
  ts: number,
  timeZone: string,
  nowTs = Math.floor(Date.now() / 1000),
): string {
  const parts = getDateTimeParts(timestampMilliseconds(ts), timeZone);
  const nowParts = getDateTimeParts(timestampMilliseconds(nowTs), timeZone);

  const month = MONTH_NAMES_GENITIVE[parts.month - 1] ?? pad2(parts.month);

  if (parts.year === nowParts.year) {
    return `${parts.day} ${month}`;
  }

  return `${parts.day} ${month} ${parts.year}`;
}

export function formatTime(ts: number, timeZone: string): string {
  const parts = getDateTimeParts(timestampMilliseconds(ts), timeZone);

  return `${pad2(parts.hour)}:${pad2(parts.minute)}`;
}

export function timestampToDateTimeLocal(
  ts: number,
  timeZone: string,
): string {
  const parts = getDateTimeParts(timestampMilliseconds(ts), timeZone);

  return (
    `${padYear(parts.year)}-${pad2(parts.month)}-${pad2(parts.day)}` +
    `T${pad2(parts.hour)}:${pad2(parts.minute)}`
  );
}

/**
 * Создаёт условную UTC-метку из календарных компонентов.
 * Использование setUTCFullYear исключает преобразование годов 1–99 в 1901–1999.
 */
function partsAsUtcMilliseconds(parts: DateTimeParts): number {
  const date = new Date(0);

  date.setUTCFullYear(parts.year, parts.month - 1, parts.day);
  date.setUTCHours(parts.hour, parts.minute, parts.second, 0);

  return date.getTime();
}

function sameDateTime(a: DateTimeParts, b: DateTimeParts): boolean {
  return (
    a.year === b.year &&
    a.month === b.month &&
    a.day === b.day &&
    a.hour === b.hour &&
    a.minute === b.minute &&
    a.second === b.second
  );
}

function isValidCalendarDate(parts: DateTimeParts): boolean {
  if (
    parts.year < 1 ||
    parts.year > 9999 ||
    parts.month < 1 ||
    parts.month > 12 ||
    parts.day < 1 ||
    parts.day > 31 ||
    parts.hour < 0 ||
    parts.hour > 23 ||
    parts.minute < 0 ||
    parts.minute > 59 ||
    parts.second < 0 ||
    parts.second > 59
  ) {
    return false;
  }

  const date = new Date(partsAsUtcMilliseconds(parts));

  return (
    date.getUTCFullYear() === parts.year &&
    date.getUTCMonth() + 1 === parts.month &&
    date.getUTCDate() === parts.day &&
    date.getUTCHours() === parts.hour &&
    date.getUTCMinutes() === parts.minute &&
    date.getUTCSeconds() === parts.second
  );
}

/**
 * Преобразует локальное время поездки в Unix timestamp в секундах.
 *
 * Для пропущенного при переводе часов времени возвращает null.
 * Для повторяющегося времени выбирает более ранний UTC-момент.
 * Все календарные вычисления независимы от часового пояса устройства.
 */
export function dateTimeLocalToTimestamp(
  value: string,
  timeZone: string,
): number | null {
  const match =
    /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(
      value.trim(),
    );

  if (!match || !timeZone.trim()) {
    return null;
  }

  const desired: DateTimeParts = {
    year: Number(match[1]),
    month: Number(match[2]),
    day: Number(match[3]),
    hour: Number(match[4]),
    minute: Number(match[5]),
    second: Number(match[6] ?? "0"),
  };

  if (!isValidCalendarDate(desired)) {
    return null;
  }

  const wallTimeMs = partsAsUtcMilliseconds(desired);
  const offsets = new Set<number>();
  const hourMs = 3_600_000;

  try {
    // Собираем смещения по обе стороны возможного перехода DST.
    // Это также поддерживает зоны с получасовым и 45-минутным смещением.
    for (let hours = -48; hours <= 48; hours += 6) {
      const sampleMs = wallTimeMs + hours * hourMs;
      const localParts = getDateTimeParts(sampleMs, timeZone);

      offsets.add(partsAsUtcMilliseconds(localParts) - sampleMs);
    }

    let earliestMatch: number | null = null;

    for (const offset of offsets) {
      const candidateMs = wallTimeMs - offset;
      const actual = getDateTimeParts(candidateMs, timeZone);

      if (
        sameDateTime(actual, desired) &&
        (earliestMatch === null || candidateMs < earliestMatch)
      ) {
        earliestMatch = candidateMs;
      }
    }

    return earliestMatch === null ? null : earliestMatch / 1000;
  } catch (error: unknown) {
    if (error instanceof RangeError) {
      return null;
    }

    throw error;
  }
}

/**
 * UUID v4 для idempotency_key.
 * Один ключ должен сохраняться на протяжении всех повторов одной операции.
 */
export function generateUuid(): string {
  const cryptoApi = globalThis.crypto;

  if (typeof cryptoApi?.randomUUID === "function") {
    return cryptoApi.randomUUID();
  }

  if (typeof cryptoApi?.getRandomValues !== "function") {
    throw new Error(
      "Устройство не поддерживает безопасную генерацию идентификаторов.",
    );
  }

  const bytes = cryptoApi.getRandomValues(new Uint8Array(16));

  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;

  const hex = Array.from(bytes, (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");

  return [
    hex.slice(0, 8),
    hex.slice(8, 12),
    hex.slice(12, 16),
    hex.slice(16, 20),
    hex.slice(20),
  ].join("-");
}

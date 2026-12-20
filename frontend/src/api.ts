import { getInitData } from "./telegram";

import type {
  BootstrapResponse,
  CreateExpenseRequest,
  CreateTripRequest,
  JoinTripRequest,
  MyGroupsResponse,
  TripDetailResponse,
  UpdateExpenseRequest,
  UpdateMemberRequest,
  UpdateTripRequest,
} from "./types";

const API_PREFIX = "/api";
const REQUEST_TIMEOUT_MS = 30_000;
const FILE_TIMEOUT_MS = 60_000;

type HttpMethod = "GET" | "POST" | "PATCH" | "DELETE";

interface RequestOptions {
  method?: HttpMethod;
  body?: object;
  signal?: AbortSignal;
}

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

function groupPath(groupId: number): string {
  return `${API_PREFIX}/groups/${groupId}`;
}

function tripPath(groupId: number, tripId: number): string {
  return `${groupPath(groupId)}/trips/${tripId}`;
}

function expensePath(
  groupId: number,
  tripId: number,
  expenseId: number,
): string {
  return `${tripPath(groupId, tripId)}/expenses/${expenseId}`;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function defaultErrorMessage(status: number): string {
  switch (status) {
    case 400:
      return "Некорректный запрос.";
    case 401:
      return "Сессия истекла. Откройте приложение заново из Telegram.";
    case 403:
      return "Недостаточно прав для этого действия.";
    case 404:
      return "Запрошенные данные не найдены.";
    case 409:
      return "Данные изменились. Обновите информацию перед сохранением.";
    case 422:
      return "Проверьте введённые данные.";
    case 429:
      return "Слишком много запросов. Повторите попытку позже.";
    case 502:
    case 503:
    case 504:
      return "Сервис временно недоступен. Повторите попытку позже.";
    default:
      return status >= 500
        ? "Ошибка сервера. Повторите попытку позже."
        : `Не удалось выполнить запрос (HTTP ${status}).`;
  }
}

function extractErrorDetail(payload: unknown, status: number): string {
  if (!isRecord(payload)) {
    return defaultErrorMessage(status);
  }

  const detail = payload.detail;

  if (typeof detail === "string" && detail.trim()) {
    return detail.trim();
  }

  if (Array.isArray(detail)) {
    const messages: string[] = [];

    for (const issue of detail) {
      if (!isRecord(issue) || typeof issue.msg !== "string") {
        continue;
      }

      const location = Array.isArray(issue.loc)
        ? issue.loc
            .filter(
              (part: unknown) =>
                (typeof part === "string" || typeof part === "number") &&
                part !== "body" &&
                part !== "query" &&
                part !== "path",
            )
            .join(".")
        : "";

      messages.push(location ? `${location}: ${issue.msg}` : issue.msg);
    }

    if (messages.length > 0) {
      return messages.join("\n");
    }
  }

  return defaultErrorMessage(status);
}

async function readApiError(response: Response): Promise<ApiError> {
  let payload: unknown;

  try {
    payload = await response.json();
  } catch {
    // Прокси может вернуть HTML или пустое тело ответа.
    return new ApiError(
      response.status,
      defaultErrorMessage(response.status),
    );
  }

  return new ApiError(
    response.status,
    extractErrorDetail(payload, response.status),
  );
}

/**
 * Запросы записи автоматически не повторяются.
 * При повторной отправке одной траты вызывающий код сохраняет
 * исходный idempotency_key до подтверждения результата сервером.
 */
async function request<T>(
  path: string,
  options: RequestOptions,
  accept: string,
  timeoutMs: number,
  decode: (response: Response) => Promise<T>,
): Promise<T> {
  const { method = "GET", body, signal } = options;
  const controller = new AbortController();
  const abort = (): void => controller.abort();

  if (signal?.aborted) {
    throw new DOMException("Запрос отменён", "AbortError");
  }

  signal?.addEventListener("abort", abort, { once: true });

  let timedOut = false;

  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  try {
    const headers: Record<string, string> = {
      Accept: accept,
      "X-Telegram-Init-Data": getInitData(),
    };

    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
    }

    const response = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
      referrerPolicy: "no-referrer",
    });

    if (!response.ok) {
      throw await readApiError(response);
    }

    return await decode(response);
  } catch (error: unknown) {
    if (signal?.aborted) {
      throw new DOMException("Запрос отменён", "AbortError");
    }

    if (timedOut) {
      throw new ApiError(
        0,
        method === "GET"
          ? "Сервер долго не отвечает. Проверьте подключение к интернету."
          : "Ответ сервера не получен. Перед повторной отправкой обновите данные.",
      );
    }

    if (error instanceof ApiError) {
      throw error;
    }

    if (error instanceof SyntaxError) {
      throw new ApiError(502, "Сервер вернул некорректные данные.");
    }

    throw new ApiError(
      0,
      method === "GET"
        ? "Не удалось подключиться к серверу. Проверьте интернет."
        : "Связь с сервером прервалась. Обновите данные, чтобы проверить результат.",
    );
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", abort);
  }
}

function requestJson<T>(
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  return request<T>(
    path,
    options,
    "application/json",
    REQUEST_TIMEOUT_MS,
    async (response) => {
      const contentType = response.headers.get("Content-Type") ?? "";

      if (!contentType.toLowerCase().includes("application/json")) {
        throw new ApiError(502, "Ожидался ответ сервера в формате JSON.");
      }

      return (await response.json()) as T;
    },
  );
}

function requestBlob(
  path: string,
  mediaType: string,
  signal?: AbortSignal,
): Promise<Blob> {
  return request<Blob>(
    path,
    { signal },
    mediaType,
    FILE_TIMEOUT_MS,
    async (response) => {
      const contentType = (response.headers.get("Content-Type") ?? "")
        .split(";")[0]
        .trim()
        .toLowerCase();

      if (contentType !== mediaType) {
        throw new ApiError(502, "Сервер вернул файл неожиданного формата.");
      }

      const blob = await response.blob();

      if (blob.size === 0) {
        throw new ApiError(502, "Сервер вернул пустой файл.");
      }

      return blob;
    },
  );
}

export function getMyGroups(signal?: AbortSignal): Promise<MyGroupsResponse> {
  return requestJson<MyGroupsResponse>(`${API_PREFIX}/me/groups`, { signal });
}

export function getBootstrap(
  groupId: number,
  signal?: AbortSignal,
): Promise<BootstrapResponse> {
  return requestJson<BootstrapResponse>(
    `${groupPath(groupId)}/bootstrap`,
    { signal },
  );
}

export function getTripDetail(
  groupId: number,
  tripId: number,
  signal?: AbortSignal,
): Promise<TripDetailResponse> {
  return requestJson<TripDetailResponse>(tripPath(groupId, tripId), {
    signal,
  });
}

export function createTrip(
  groupId: number,
  payload: CreateTripRequest,
  signal?: AbortSignal,
): Promise<TripDetailResponse> {
  return requestJson<TripDetailResponse>(`${groupPath(groupId)}/trips`, {
    method: "POST",
    body: payload,
    signal,
  });
}

export function updateTrip(
  groupId: number,
  tripId: number,
  payload: UpdateTripRequest,
  signal?: AbortSignal,
): Promise<TripDetailResponse> {
  return requestJson<TripDetailResponse>(tripPath(groupId, tripId), {
    method: "PATCH",
    body: payload,
    signal,
  });
}

export function closeTrip(
  groupId: number,
  tripId: number,
  options?: { force?: boolean; signal?: AbortSignal },
): Promise<TripDetailResponse> {
  const query = options?.force ? "?force=true" : "";

  return requestJson<TripDetailResponse>(
    `${tripPath(groupId, tripId)}/close${query}`,
    {
      method: "POST",
      signal: options?.signal,
    },
  );
}

export function reopenTrip(
  groupId: number,
  tripId: number,
  signal?: AbortSignal,
): Promise<TripDetailResponse> {
  return requestJson<TripDetailResponse>(
    `${tripPath(groupId, tripId)}/reopen`,
    {
      method: "POST",
      signal,
    },
  );
}

export function joinTrip(
  groupId: number,
  tripId: number,
  payload: JoinTripRequest,
  signal?: AbortSignal,
): Promise<TripDetailResponse> {
  return requestJson<TripDetailResponse>(
    `${tripPath(groupId, tripId)}/join`,
    {
      method: "POST",
      body: payload,
      signal,
    },
  );
}

export function leaveTrip(
  groupId: number,
  tripId: number,
  signal?: AbortSignal,
): Promise<TripDetailResponse> {
  return requestJson<TripDetailResponse>(
    `${tripPath(groupId, tripId)}/leave`,
    {
      method: "POST",
      signal,
    },
  );
}

export function updateMember(
  groupId: number,
  tripId: number,
  memberId: number,
  payload: UpdateMemberRequest,
  signal?: AbortSignal,
): Promise<TripDetailResponse> {
  return requestJson<TripDetailResponse>(
    `${tripPath(groupId, tripId)}/members/${memberId}`,
    {
      method: "PATCH",
      body: payload,
      signal,
    },
  );
}

export function createExpense(
  groupId: number,
  tripId: number,
  payload: CreateExpenseRequest,
  signal?: AbortSignal,
): Promise<TripDetailResponse> {
  return requestJson<TripDetailResponse>(
    `${tripPath(groupId, tripId)}/expenses`,
    {
      method: "POST",
      body: payload,
      signal,
    },
  );
}

export function updateExpense(
  groupId: number,
  tripId: number,
  expenseId: number,
  payload: UpdateExpenseRequest,
  signal?: AbortSignal,
): Promise<TripDetailResponse> {
  return requestJson<TripDetailResponse>(
    expensePath(groupId, tripId, expenseId),
    {
      method: "PATCH",
      body: payload,
      signal,
    },
  );
}

export function deleteExpense(
  groupId: number,
  tripId: number,
  expenseId: number,
  expectedVersion?: number | null,
  signal?: AbortSignal,
): Promise<TripDetailResponse> {
  const query =
    expectedVersion === undefined || expectedVersion === null
      ? ""
      : `?expected_version=${encodeURIComponent(String(expectedVersion))}`;

  return requestJson<TripDetailResponse>(
    `${expensePath(groupId, tripId, expenseId)}${query}`,
    {
      method: "DELETE",
      signal,
    },
  );
}

/**
 * Владелец URL освобождает его через URL.revokeObjectURL(url)
 * при закрытии фотографии или размонтировании компонента.
 */
export async function fetchReceiptBlobUrl(
  groupId: number,
  tripId: number,
  expenseId: number,
  signal?: AbortSignal,
): Promise<string> {
  const blob = await requestBlob(
    `${expensePath(groupId, tripId, expenseId)}/receipt`,
    "image/jpeg",
    signal,
  );

  return URL.createObjectURL(blob);
}

export async function downloadReportHtml(
  groupId: number,
  tripId: number,
  signal?: AbortSignal,
): Promise<void> {
  const blob = await requestBlob(
    `${tripPath(groupId, tripId)}/report.html`,
    "text/html",
    signal,
  );

  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");

  link.href = url;
  link.download = "balans.html";
  link.rel = "noopener noreferrer";
  link.style.display = "none";

  try {
    document.body.appendChild(link);
    link.click();
  } finally {
    link.remove();

    // WebKit может начать чтение Blob после завершения click().
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
  }
}

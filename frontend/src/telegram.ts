type ImpactStyle = "light" | "medium" | "heavy";
type NotificationType = "success" | "warning" | "error";
type BackButtonCallback = () => void;

interface TelegramBackButton {
  show(): void;
  hide(): void;
  onClick(callback: BackButtonCallback): void;
  offClick(callback: BackButtonCallback): void;
}

interface TelegramHapticFeedback {
  impactOccurred?(style: ImpactStyle): void;
  notificationOccurred?(type: NotificationType): void;
  selectionChanged?(): void;
}

interface TelegramWebApp {
  readonly initData: string;
  readonly initDataUnsafe?: {
    readonly start_param?: string;
  };
  readonly colorScheme?: "light" | "dark";
  readonly BackButton?: TelegramBackButton;
  readonly HapticFeedback?: TelegramHapticFeedback;
  ready(): void;
  expand(): void;
  enableClosingConfirmation?(): void;
  disableClosingConfirmation?(): void;
  isVersionAtLeast?(version: string): boolean;
  onEvent?(eventType: string, eventHandler: () => void): void;
  offEvent?(eventType: string, eventHandler: () => void): void;
}

declare global {
  interface Window {
    Telegram?: {
      WebApp?: TelegramWebApp;
    };
  }
}

export interface StartParam {
  groupId: number;
  expenseId: number | null;
}

let registeredBackButton: TelegramBackButton | null = null;
let registeredBackCallback: BackButtonCallback | null = null;

function getWebApp(): TelegramWebApp | undefined {
  return typeof window === "undefined"
    ? undefined
    : window.Telegram?.WebApp;
}

/**
 * Ошибки нативного Telegram API не должны прерывать работу интерфейса.
 */
function runNative(action: () => void): void {
  try {
    action();
  } catch {
    // Старые версии WebView могут не поддерживать отдельные методы.
  }
}

function supportsVersion(app: TelegramWebApp, version: string): boolean {
  try {
    return app.isVersionAtLeast?.(version) ?? true;
  } catch {
    return false;
  }
}

export function getInitData(): string {
  return getWebApp()?.initData ?? "";
}

export function isInsideTelegram(): boolean {
  return getInitData().length > 0;
}

/**
 * Параметр запуска используется только для навигации.
 * Авторизацию и проверку членства выполняет сервер.
 */
export function getStartParam(): string | null {
  const startParam = getWebApp()?.initDataUnsafe?.start_param?.trim();

  if (startParam) {
    return startParam;
  }

  if (typeof window === "undefined") {
    return null;
  }

  const query = new URLSearchParams(window.location.search);

  return (
    query.get("startapp")?.trim() ||
    query.get("tgWebAppStartParam")?.trim() ||
    null
  );
}

export function parseStartParam(raw: string | null): StartParam | null {
  if (raw === null) {
    return null;
  }

  const match = /^g_(\d+)(?:_e_(\d+))?$/.exec(raw.trim());

  if (!match) {
    return null;
  }

  const groupId = Number(match[1]);
  const expenseId = match[2] === undefined ? null : Number(match[2]);

  if (
    !Number.isSafeInteger(groupId) ||
    (expenseId !== null && !Number.isSafeInteger(expenseId))
  ) {
    return null;
  }

  return { groupId, expenseId };
}

function syncTelegramTheme(app: TelegramWebApp): void {
  if (
    typeof document === "undefined" ||
    document.documentElement.classList.contains("dev-preview")
  ) {
    return;
  }

  if (app.colorScheme === "light" || app.colorScheme === "dark") {
    document.documentElement.dataset.theme = app.colorScheme;
  }
}

export function initTelegramWebApp(): void {
  const app = getWebApp();

  if (!app) {
    return;
  }

  runNative(() => app.ready());
  runNative(() => app.expand());
  runNative(() => syncTelegramTheme(app));
  runNative(() => app.onEvent?.("themeChanged", () => syncTelegramTheme(app)));
}

export function setBackButton(
  visible: boolean,
  onClick?: BackButtonCallback,
): void {
  const previousButton = registeredBackButton;
  const previousCallback = registeredBackCallback;

  registeredBackButton = null;
  registeredBackCallback = null;

  if (previousButton && previousCallback) {
    runNative(() => previousButton.offClick(previousCallback));
  }

  const app = getWebApp();
  const button = app?.BackButton;

  if (!app || !button || !supportsVersion(app, "6.1")) {
    return;
  }

  if (!visible) {
    runNative(() => button.hide());
    return;
  }

  if (onClick) {
    const callback = (): void => {
      // Защита от устаревшего обработчика при сбое offClick.
      if (registeredBackCallback === callback) {
        onClick();
      }
    };

    registeredBackButton = button;
    registeredBackCallback = callback;

    runNative(() => button.onClick(callback));
  }

  runNative(() => button.show());
}

export function setClosingConfirmation(enabled: boolean): void {
  const app = getWebApp();

  if (!app || !supportsVersion(app, "6.2")) {
    return;
  }

  runNative(() => {
    if (enabled) {
      app.enableClosingConfirmation?.();
    } else {
      app.disableClosingConfirmation?.();
    }
  });
}

export function hapticImpact(style: ImpactStyle = "light"): void {
  const app = getWebApp();

  if (!app || !supportsVersion(app, "6.1")) {
    return;
  }

  runNative(() => app.HapticFeedback?.impactOccurred?.(style));
}

export function hapticNotification(type: NotificationType): void {
  const app = getWebApp();

  if (!app || !supportsVersion(app, "6.1")) {
    return;
  }

  runNative(() => app.HapticFeedback?.notificationOccurred?.(type));
}

export function hapticSelection(): void {
  const app = getWebApp();

  if (!app || !supportsVersion(app, "6.1")) {
    return;
  }

  runNative(() => app.HapticFeedback?.selectionChanged?.());
}

export async function copyText(text: string): Promise<boolean> {
  try {
    if (
      typeof navigator !== "undefined" &&
      typeof navigator.clipboard?.writeText === "function"
    ) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Некоторые WebView запрещают Clipboard API.
  }

  if (typeof document === "undefined" || !document.body) {
    return false;
  }

  const activeElement = document.activeElement;
  const selection = document.getSelection();
  const ranges: Range[] = [];

  if (selection) {
    for (let index = 0; index < selection.rangeCount; index += 1) {
      ranges.push(selection.getRangeAt(index).cloneRange());
    }
  }

  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.readOnly = true;
  textarea.tabIndex = -1;
  textarea.setAttribute("aria-hidden", "true");

  Object.assign(textarea.style, {
    position: "fixed",
    top: "0",
    left: "0",
    width: "1px",
    height: "1px",
    padding: "0",
    border: "0",
    opacity: "0",
    fontSize: "16px",
    pointerEvents: "none",
  });

  try {
    document.body.appendChild(textarea);
    textarea.focus({ preventScroll: true });
    textarea.select();
    textarea.setSelectionRange(0, text.length);

    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    textarea.remove();

    try {
      if (activeElement instanceof HTMLElement && activeElement.isConnected) {
        activeElement.focus({ preventScroll: true });
      }

      if (selection) {
        selection.removeAllRanges();

        for (const range of ranges) {
          selection.addRange(range);
        }
      }
    } catch {
      // DOM мог измениться во время копирования.
    }
  }
}

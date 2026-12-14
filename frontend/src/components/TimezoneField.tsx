import { useState } from "preact/hooks";

export const TIMEZONES = [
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

export function validTimezone(value: string): boolean {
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

interface TimezoneFieldProps {
  value: string;
  onChange: (value: string) => void;
}

export function TimezoneField({ value, onChange }: TimezoneFieldProps) {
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

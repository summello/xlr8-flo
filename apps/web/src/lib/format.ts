import { currentLocale, formatPreferences } from "./preferences";

type Value = string | Date | null | undefined;

const cache = new Map<string, Intl.DateTimeFormat>();

function formatter(options: Intl.DateTimeFormatOptions): Intl.DateTimeFormat {
  const { timeZone } = formatPreferences();
  const key = JSON.stringify([currentLocale(), timeZone, options]);
  let found = cache.get(key);
  if (!found) {
    found = new Intl.DateTimeFormat(currentLocale(), { ...options, ...(timeZone ? { timeZone } : {}) });
    cache.set(key, found);
  }
  return found;
}

/** UX-007: stored values stay canonical; only the display follows the person's locale and zone. */
function show(value: Value, options: Intl.DateTimeFormatOptions): string {
  if (value === null || value === undefined || value === "") return "—";
  // A date-only value is a calendar day, never shifted by the viewer's zone.
  if (typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value)) {
    return new Intl.DateTimeFormat(currentLocale(), { ...options, timeZone: "UTC" }).format(new Date(`${value}T00:00:00Z`));
  }
  const date = typeof value === "string" ? new Date(value) : value;
  return Number.isNaN(date.getTime()) ? String(value) : formatter(options).format(date);
}

export const formatDate = (value: Value): string => show(value, { dateStyle: "medium" });
export const formatDateTime = (value: Value): string => show(value, { dateStyle: "medium", timeStyle: "short" });
export const formatTime = (value: Value): string => show(value, { timeStyle: "short" });

const numbers = new Map<string, Intl.NumberFormat>();

export function formatNumber(n: number, options: Intl.NumberFormatOptions = {}): string {
  const key = JSON.stringify([currentLocale(), options]);
  let found = numbers.get(key);
  if (!found) {
    found = new Intl.NumberFormat(currentLocale(), options);
    numbers.set(key, found);
  }
  return found.format(n);
}

/** A `YYYY-MM-DD` period start as "Oct 2026" (a calendar month, never zone-shifted). */
export const formatMonth = (value: string): string => show(value, { year: "numeric", month: "short" });

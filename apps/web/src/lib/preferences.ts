import { useSyncExternalStore } from "react";

/** The signed-in person's display preferences; null = the browser's own (UX-007). */
export type FormatPreferences = { locale: string | null; timeZone: string | null };

let current: FormatPreferences = { locale: null, timeZone: null };
const listeners = new Set<() => void>();

export function setFormatPreferences(next: { locale?: string | null; timeZone?: string | null }): void {
  const merged = { locale: next.locale ?? null, timeZone: next.timeZone ?? null };
  if (merged.locale === current.locale && merged.timeZone === current.timeZone) return;
  current = merged;
  listeners.forEach((listener) => listener());
}

export const formatPreferences = (): FormatPreferences => current;

/** `undefined` lets Intl use the browser locale. */
export const currentLocale = (): string | undefined => current.locale ?? undefined;

export function usePreferences(): FormatPreferences {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    formatPreferences,
  );
}

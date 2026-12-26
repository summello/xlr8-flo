import { useSyncExternalStore } from "react";

import { apiClient } from "../../api/client";
import type { components } from "../../api/generated/schema";
import { writeHeaders } from "../auth/api";

export type NotificationItem = components["schemas"]["NotificationRead"];

/** One unread count for the header bell and the /notifications page (same store pattern as lib/preferences.ts). */
let count = 0;
let lastFetch = Number.NEGATIVE_INFINITY;
const listeners = new Set<() => void>();
const THROTTLE_MS = 60_000;

const set = (next: number) => {
  if (next === count) return;
  count = next;
  listeners.forEach((listener) => listener());
};

export const useUnreadCount = (): number =>
  useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => count,
    () => count,
  );

/**
 * Fetch the unread count at most once per 60 s. Called on mount, route change and tab-visible only: there is no
 * timer, because a tab left open overnight would wake Neon every few minutes (Nov 2026 compute outage).
 * ponytail: upgrade to server push only after graduation off the free plan.
 */
export async function refreshUnread(now: number = Date.now()): Promise<void> {
  if (now - lastFetch < THROTTLE_MS) return;
  lastFetch = now;
  try {
    const { data } = await apiClient.GET("/api/v1/notifications", { params: { query: { unread: true, page_size: 1 } } });
    if (data && lastFetch === now) set(data.unread_count); // not after a reset
  } catch {
    /* the badge keeps its last value; the next trigger retries */
  }
}

/** Same-origin paths only (defence in depth; the server already authorizes links). */
export const safeLink = (link: string): boolean =>
  link.startsWith("/") && !link.startsWith("//") && !link.includes("\\");

/** Mark one row read. Failure is silent: the caller navigates anyway and the next trigger refreshes the count. */
export async function markRead(id: string): Promise<void> {
  try {
    const { response } = await apiClient.POST("/api/v1/notifications/{id}/read", {
      params: { path: { id } },
      headers: writeHeaders(),
    });
    if (response.ok) markedOne();
  } catch {
    /* see above */
  }
}

let markAllKey: string | null = null;

/** Mark everything read; true on success. A retry of a failed click reuses that click's Idempotency-Key. */
export async function markAllRead(): Promise<boolean> {
  markAllKey ??= crypto.randomUUID();
  try {
    const { response } = await apiClient.POST("/api/v1/notifications/read-all", {
      headers: { ...writeHeaders(), "Idempotency-Key": markAllKey },
    });
    if (!response.ok) return false;
    markAllKey = null;
    markedAll();
    return true;
  } catch {
    return false;
  }
}

/** Mark a row read (once, if unread), then follow its link only if it is a same-origin path. */
export function openNotification(item: NotificationItem, navigate: (href: string) => void): void {
  if (item.read_at === null) void markRead(item.id);
  if (safeLink(item.link)) navigate(item.link);
}

export const syncUnread = set;
export const markedOne = (): void => set(Math.max(0, count - 1));
const allRead = new Set<() => void>();
export const markedAll = (): void => {
  set(0);
  allRead.forEach((listener) => listener());
};
/** "Mark all as read" worked, here or in the bell. */
export function onAllRead(listener: () => void): () => void {
  allRead.add(listener);
  return () => void allRead.delete(listener);
}

/** Leaving the signed-in shell: the next person starts from nothing. Also each test. */
export function resetUnread(): void {
  set(0);
  lastFetch = Number.NEGATIVE_INFINITY;
  markAllKey = null;
}

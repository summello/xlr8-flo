import { useSyncExternalStore } from "react";

import { apiClient } from "../api/client";
import type { components } from "../api/generated/schema";

/** TEN-007: what /me says about the organization's suspension. Server-sourced; never URL, storage or build flag. */
export type TenantStatus = {
  accessEnded: boolean;
  administrator: boolean;
  /** ISO instant the grace ends; null when the organization is not suspended. */
  readOnlyUntil: string | null;
  /** A write the server refused after the page loaded; only a route change clears it. */
  refused: boolean;
  /** That refusal met a page opened while writable: keep its form and controls mounted, so nothing typed is lost. */
  keepForm: boolean;
  /** The trial plan's facts from /me; null for any other plan. */
  trial: Trial | null;
};

type Trial = components["schemas"]["TrialStatus"];

let status: TenantStatus = { accessEnded: false, administrator: false, readOnlyUntil: null, refused: false, keepForm: false, trial: null };
const listeners = new Set<() => void>();
const set = (next: TenantStatus) => { status = next; listeners.forEach((listener) => listener()); };

/** True while the organization is suspended and still readable. */
export const isReadOnly = (): boolean => status.readOnlyUntil !== null || status.refused;

export function useTenantStatus(): TenantStatus {
  return useSyncExternalStore((listener) => { listeners.add(listener); return () => { listeners.delete(listener); }; }, () => status, () => status);
}

/** Whether write controls are left out. Decided by what the page was opened with, never by a refusal on it. */
export const useReadOnly = (): boolean => { const current = useTenantStatus(); return current.readOnlyUntil !== null && !current.keepForm; };

export const tenantStatus = (): TenantStatus => status;

/** Why writing is off, for the sentences that name it (trial.md section 5). `ended` is true only when the trial caused it. */
export const useBlockedReason = (): string => (useTenantStatus().trial?.ended ? "the trial has ended" : "the organization is suspended");

type Organization = { access_ended: boolean; administrator: boolean; suspended: { read_only_until: string } | null; trial?: Trial | null } | null | undefined;

export function applyOrganization(organization: Organization): void {
  set({
    accessEnded: organization?.access_ended === true,
    administrator: organization?.administrator === true,
    readOnlyUntil: organization?.suspended?.read_only_until ?? null,
    refused: status.refused,
    keepForm: status.keepForm,
    trial: organization?.trial ?? null,
  });
}

/** Re-read the strip's facts after a refused write. */
export function refreshStatus(): void {
  void apiClient.GET("/api/v1/auth/me").then(({ data }) => { if (data) applyOrganization(data.organization); }).catch(() => { /* The strip keeps what it has. */ });
}

export const clearRefusal = (): void => { if (status.refused) set({ ...status, refused: false, keepForm: false }); };

// Writes nobody pressed a button for: a refusal there is not news (grid preferences, the tour outcome).
const BACKGROUND = /^\/api\/v1\/(me\/grid-preferences\/|auth\/me$)/;

const quiet = new Set<string>();

/** A POST the page sends by itself on load: a suspended refusal of it raises no alert, only the strip. */
export async function unprompted<T>(pathname: string, send: () => Promise<T>): Promise<T> {
  quiet.add(pathname);
  try { return await send(); } finally { quiet.delete(pathname); }
}

export const isSuspendedRefusal = (error: unknown): boolean => (error as { checks?: { problem?: string } } | undefined)?.checks?.problem === "organization_suspended";

/** One place for every refused write (shared fetch and client observers in the root route). */
export function noticeRefusedWrite(method: string, url: URL, response: Response): void {
  if (response.status !== 403 || method === "GET" || method === "HEAD" || BACKGROUND.test(url.pathname)) return;
  if (quiet.has(url.pathname)) { refreshStatus(); return; }
  void response.clone().json().then((problem: { checks?: { problem?: string } }) => {
    const kind = problem.checks?.problem;
    if (kind === "organization_suspended") { set({ ...status, refused: true, keepForm: status.keepForm || status.readOnlyUntil === null }); refreshStatus(); }
    else if (kind === "organization_access_ended") refreshStatus();
  }).catch(() => { /* Not a problem body: another 403. */ });
}

import type { Page } from "@playwright/test";

export const row = (event: string, over: Record<string, unknown> = {}) => ({
  event, label: event, category: "Approvals", channels_offered: ["in_app", "email"], in_app: true, email: true, locked: false, ...over,
});
export const ROWS = [
  row("Approval requested"),
  row("Approval overdue"),
  row("Budget alert", { category: "Budget", channels_offered: ["in_app"], email: false }),
  row("Security notice", { category: "Security", locked: true }),
];

export type Calls = { patches: { body: Record<string, unknown>; ifMatch: string | null }[]; puts: { event: string; body: Record<string, unknown> }[] };

/** Stubs /me (ETag e1, e2 ... after each save), the preference list and the PUTs; `failEvent` answers 500. */
export async function stubPreferences(page: Page, opts: { me?: Record<string, unknown>; conflictOnce?: boolean; failEvent?: string; reject?: { field: string; message: string }[] } = {}): Promise<Calls> {
  const calls: Calls = { patches: [], puts: [] };
  let me = { display_name: "Ada", locale: null, time_zone: null, theme: "system", onboarding_tour: "dismissed", ...opts.me };
  let version = 1;
  let conflict = opts.conflictOnce ?? false;
  const json = (body: unknown, status = 200, etag?: string) => ({ status, contentType: "application/json", headers: etag ? { ETag: etag } as Record<string, string> : {} as Record<string, string>, body: JSON.stringify(body) });
  await page.route("**/api/v1/auth/sessions", (r) => r.fulfill(json([])));
  await page.route("**/api/v1/auth/assistants", (r) => r.fulfill(json({ title: "Not found" }, 404)));
  await page.route("**/api/v1/auth/organizations", (r) => r.fulfill(json({ items: [], current_org_id: "x" })));
  await page.route("**/api/v1/auth/me", (r) => {
    if (r.request().method() === "PATCH") {
      calls.patches.push({ body: r.request().postDataJSON(), ifMatch: r.request().headers()["if-match"] ?? null });
      if (opts.reject) return r.fulfill(json({ title: "Invalid", errors: opts.reject }, 422));
      if (conflict) { conflict = false; version += 1; return r.fulfill(json({ title: "Stale" }, 409)); }
      me = { ...me, ...r.request().postDataJSON() };
      version += 1;
      return r.fulfill(json(me, 200, `"e${version}"`));
    }
    return r.fulfill(json(me, 200, `"e${version}"`));
  });
  await page.route("**/api/v1/me/notification-preferences", (r) => r.fulfill(json({ items: ROWS })));
  await page.route("**/api/v1/me/notification-preferences/*", (r) => {
    const event = decodeURIComponent(new URL(r.request().url()).pathname.split("/").pop()!);
    const body = r.request().postDataJSON();
    calls.puts.push({ event, body });
    if (event === opts.failEvent) return r.fulfill(json({ title: "Boom" }, 500));
    return r.fulfill(json({ ...ROWS.find((x) => x.event === event), ...body }));
  });
  return calls;
}

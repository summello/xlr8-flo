import type { Page } from "@playwright/test";

export const notification = (n: number, read: boolean, link = "/approvals") => ({
  id: `${n}${n}${n}${n}${n}${n}${n}${n}-1111-4111-8111-111111111111`,
  event: "approval.requested",
  title: `Approval requested ${n}`,
  reference: `REQ-000${n}`,
  link,
  created_at: "2026-12-09T10:00:00Z",
  read_at: read ? "2026-12-09T11:00:00Z" : null,
});

export type Seen = { gets: URL[]; posts: { url: string; headers: Record<string, string> }[] };

/** Stubs the notification API; `unread` is what the API reports until read-all. */
export async function stubNotifications(page: Page, items: ReturnType<typeof notification>[], unread = 2): Promise<Seen> {
  const seen: Seen = { gets: [], posts: [] };
  await page.route("**/api/v1/auth/sessions", (route) => route.fulfill({ status: 200, contentType: "application/json", body: "[]" }));
  await page.route("**/api/v1/notifications?*", (route) => {
    const url = new URL(route.request().url());
    seen.gets.push(url);
    const size = Number(url.searchParams.get("page_size"));
    const rows = url.searchParams.get("unread") === "true" ? items.filter((i) => i.read_at === null) : items;
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ items: rows.slice(0, size), next_cursor: null, unread_count: unread }),
    });
  });
  await page.route("**/api/v1/notifications/**", (route) => {
    seen.posts.push({ url: route.request().url(), headers: route.request().headers() });
    return route.fulfill({ status: 200, contentType: "application/json", body: route.request().url().endsWith("read-all") ? '{"marked":2}' : JSON.stringify(items[0]) });
  });
  return seen;
}

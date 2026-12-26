import { expect, test } from "@playwright/test";

import { notification, stubNotifications } from "./notifications-fixture";

const items = [notification(1, false), notification(2, false, "//evil.example"), notification(3, true)];

test("happy path: badge, panel, mark all, View All", async ({ page }) => {
  const seen = await stubNotifications(page, items);
  await page.goto("/organization");
  await page.locator(".app-shell").waitFor();
  const bell = page.getByRole("button", { name: "Notifications, 2 unread" });
  await expect(bell).toBeVisible();
  await bell.click();
  const panel = page.getByRole("region", { name: "Notifications" });
  await expect(panel.getByRole("link")).toHaveCount(3); // two safe rows + View All; the unsafe row is a button
  await expect(panel.getByText("Unread")).toHaveCount(2);
  await panel.getByRole("button", { name: "Mark All as Read" }).click();
  expect(seen.posts.at(-1)!.url).toContain("/notifications/read-all");
  expect(seen.posts.at(-1)!.headers["idempotency-key"]).toBeTruthy();
  await expect(page.getByRole("button", { name: "Notifications", exact: true })).toBeVisible();
  await expect(panel.getByRole("button", { name: "Mark All as Read" })).toBeDisabled();
  await panel.getByRole("link", { name: "View All" }).click();
  await expect(page).toHaveURL(/\/notifications$/);
  await expect(page.getByRole("heading", { level: 1, name: "Notifications" })).toBeVisible();
});

test("keyboard only: Tab to bell, Enter, Tab to a row, Enter navigates; Escape returns focus; Tab out closes", async ({ page }) => {
  await stubNotifications(page, items);
  await page.goto("/organization");
  await page.locator(".app-shell").waitFor();
  const bell = page.getByRole("button", { name: /^Notifications/ });
  await bell.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("region", { name: "Notifications" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(bell).toBeFocused();
  await expect(page.getByRole("region", { name: "Notifications" })).toBeHidden();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("link", { name: /Approval requested 1/ })).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: /Approval requested 1/ })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/approvals$/);
  // The new route takes focus on a later frame; focusing the bell before that lets main steal it back.
  await expect(page.locator("#main-content")).toBeFocused();
  // Tab past View All closes the panel.
  await bell.focus();
  await page.keyboard.press("Enter");
  await page.getByRole("link", { name: "View All" }).focus();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("region", { name: "Notifications" })).toBeHidden();
});

test("an unsafe link marks read but does not navigate", async ({ page }) => {
  const seen = await stubNotifications(page, items);
  await page.goto("/organization");
  await page.locator(".app-shell").waitFor();
  await page.getByRole("button", { name: /^Notifications/ }).click();
  const row = page.getByRole("button", { name: /Approval requested 2/ });
  await expect(row).toHaveAttribute("type", "button");
  await row.click({ modifiers: ["Shift"] });
  await expect(page).toHaveURL(/\/organization$/);
  expect(seen.posts.some((p) => p.url.includes("/read"))).toBe(true);
});

test("page: tabs query, empty state copy", async ({ page }) => {
  const seen = await stubNotifications(page, [notification(3, true)], 0);
  await page.goto("/notifications");
  await page.locator(".app-shell").waitFor();
  await expect(page.getByText("Approval requested 3")).toBeVisible();
  await page.getByRole("tab", { name: "Unread" }).click();
  await expect(page.getByText("You're all caught up.")).toBeVisible();
  expect(seen.gets.some((u) => u.searchParams.get("unread") === "true" && u.searchParams.get("page_size") === "20")).toBe(true);
  await expect(page.getByRole("link", { name: "Notification Settings" })).toHaveAttribute("href", "/settings/preferences#notifications");
});

test("E30-S13: marking all read in the bell updates the open inbox, and the Unread tab empties", async ({ page }) => {
  await stubNotifications(page, items);
  await page.goto("/notifications");
  const inbox = page.getByRole("region", { name: "Notification inbox" });
  await expect(inbox.getByText("Unread", { exact: true })).toHaveCount(3); // the tab and two rows
  await page.getByRole("button", { name: "Notifications, 2 unread" }).click();
  await page.getByRole("region", { name: "Notifications", exact: true }).getByRole("button", { name: "Mark All as Read" }).click();
  await expect(inbox.getByText("Unread", { exact: true })).toHaveCount(1);
  await expect(inbox.getByRole("listitem")).toHaveCount(3);
});

test("E30-S13: marking all read from the Unread tab leaves nothing in it", async ({ page }) => {
  await stubNotifications(page, items);
  await page.goto("/notifications");
  const inbox = page.getByRole("region", { name: "Notification inbox" });
  await inbox.getByRole("tab", { name: "Unread" }).click();
  await expect(inbox.getByRole("listitem")).toHaveCount(2);
  await inbox.getByRole("button", { name: "Mark All as Read" }).click();
  await expect(inbox.getByText("You're all caught up.")).toBeVisible();
  await expect(inbox.getByRole("listitem")).toHaveCount(0);
});

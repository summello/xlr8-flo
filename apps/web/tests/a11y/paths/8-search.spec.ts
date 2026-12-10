import { expect, test } from "@playwright/test";
import { activate, announce, axe, focusOk, press, reducedMotionSame, reflow, tabTo, THEMES, useTheme } from "./helpers";

test.setTimeout(180_000); // Many keyboard steps, each with an axe pass in a theme: well past the 30 s CI default.

// Path 8: search and the command menu. Keyboard only; the API is mocked.
const uuid = (n: number) => `${n}${n}${n}${n}${n}${n}${n}${n}-1111-4111-8111-111111111111`;
const group = (type: string, number: string, label: string, status: string, id: number, more = false) => ({ type, more, hits: [{ id: uuid(id), number, label, status }] });
const groups = [
  group("project", "PRJ-0001", "Plant renewal", "active", 1),
  group("requisition", "REQ-0001", "Pump set", "sourced", 2),
  group("rfq", "RFQ-0001", "Pump tender", "published", 3),
  group("purchase_order", "PO-0001", "Pump order", "issued", 4, true),
  group("vendor", "VEN-0001", "Acme Pumps", "active", 5),
];

for (const theme of THEMES) {
  test(`path 8 search and the command menu by keyboard only (${theme})`, async ({ page }) => {
    await useTheme(page, theme);
    await page.route("**/api/v1/auth/sessions", route => route.fulfill({ status: 200, contentType: "application/json", body: "[]" }));
    await page.route("**/api/v1/search?*", route => {
      const q = new URL(route.request().url()).searchParams.get("q");
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ q, groups }) });
    });
    await page.goto("/");
    await page.locator(".app-shell").waitFor();

    // Start from a focused control, as a keyboard user is: Escape returns focus to where it was.
    await page.locator(".command-trigger").focus();
    await page.keyboard.press("ControlOrMeta+k");
    const dialog = page.getByRole("dialog", { name: "Command menu" });
    await expect(dialog).toBeVisible();
    await focusOk(page, "palette opened");
    await announce(page, () => page.keyboard.type("00"), /results/);
    const first = dialog.getByRole("option", { name: "PRJ-0001 Plant renewal" });
    await expect(first).toHaveAttribute("aria-selected", "true");
    await axe(page, "command menu with results");
    await press(page, "ArrowDown");
    await expect(dialog.getByRole("option", { name: "REQ-0001 Pump set" })).toHaveAttribute("aria-selected", "true");
    // The palette's own live line says what is listed, so results are heard as they arrive (A11Y-007).
    await press(page, "Escape");
    await expect(dialog).toBeHidden();

    // The results page.
    await page.goto("/search?q=00");
    await expect(page.getByRole("heading", { level: 1, name: "Search" })).toBeVisible();
    await expect(page.locator(".search-page h2")).toHaveText(["Projects", "Requisitions", "RFQs", "Purchase orders", "Vendors"]);
    await axe(page, "search results");
    await reflow(page);
    await reducedMotionSame(page, page.getByRole("searchbox", { name: "Search records" }));
    const field = page.getByRole("searchbox", { name: "Search records" });
    await tabTo(page, field);
    const hits = await page.locator(".search-hit").all();
    for (const hit of hits) await tabTo(page, hit);
    for (let i = 1; i < hits.length; i++) await press(page, "Shift+Tab"); // back to the first hit; Tab past the last would leave the page
    await announce(page, () => press(page, "Enter"), /^Project$/);
    await expect(page).toHaveURL(new RegExp(`/projects/${uuid(1)}$`));
  });
}

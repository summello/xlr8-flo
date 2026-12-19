import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { stubPreferences } from "./preferences-fixture";

const open = async (page: Page, hash = "") => {
  await page.goto(`/settings/preferences${hash}`);
  await page.locator(".app-shell").waitFor();
  await expect(page.getByRole("heading", { level: 2, name: "Display" })).toBeVisible();
};

test("happy path: theme alone sends exactly {theme} with If-Match and applies without reload", async ({ page }) => {
  const calls = await stubPreferences(page);
  await open(page);
  await page.getByLabel("Dark").check();
  await expect(page.getByText("1 unsaved change")).toHaveCount(1);
  await page.getByRole("button", { name: "Save Display" }).click();
  await expect(page.getByText("Saved.")).toBeVisible();
  expect(calls.patches).toEqual([{ body: { theme: "dark" }, ifMatch: '"e1"' }]);
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  expect(await page.evaluate(() => localStorage.getItem("xlr8flo.theme"))).toBe("dark");
});

test("Browser Default sends null; the preview follows the pending locale before save", async ({ page }) => {
  const calls = await stubPreferences(page, { me: { locale: "en-US" } });
  await open(page);
  await page.getByLabel("Language and Region", { exact: true }).selectOption("de-DE");
  await expect(page.getByText(/Amounts will look like\s*1\.234\.567,89/)).toBeVisible();
  await page.getByLabel("Language and Region", { exact: true }).selectOption("");
  await page.getByRole("button", { name: "Save Display" }).click();
  await expect(page.getByText("Saved.")).toBeVisible();
  expect(calls.patches[0]!.body).toEqual({ locale: null });
});

test("a 409 keeps pending values, says so, and a second save with the fresh ETag succeeds", async ({ page }) => {
  const calls = await stubPreferences(page, { conflictOnce: true });
  await open(page);
  await page.getByLabel("Dark").check();
  await page.getByRole("button", { name: "Save Display" }).click();
  await expect(page.getByText("Your profile changed in another tab. Your choices are still here — review and save again.")).toBeVisible();
  await expect(page.getByLabel("Dark")).toBeChecked();
  expect(calls.patches).toHaveLength(1);
  await page.getByRole("button", { name: "Save Display" }).click();
  await expect(page.getByText("Saved.")).toBeVisible();
  expect(calls.patches[1]!.ifMatch).toBe('"e2"');
});

test("an unlisted stored locale and zone stay selected and are never sent", async ({ page }) => {
  const calls = await stubPreferences(page, { me: { locale: "pl-PL", time_zone: "Asia/Calcutta" } });
  await open(page);
  await expect(page.getByLabel("Language and Region", { exact: true })).toHaveValue("pl-PL");
  await expect(page.getByLabel("Language and Region", { exact: true }).locator("option:checked")).toContainText("(current)");
  await expect(page.getByLabel("Time Zone", { exact: true })).toHaveValue("Asia/Calcutta");
  await page.getByLabel("Dark").check();
  await page.getByRole("button", { name: "Save Display" }).click();
  await expect(page.getByText("Saved.")).toBeVisible();
  expect(calls.patches[0]!.body).toEqual({ theme: "dark" });
});

test("notifications: only changed rows are PUT, locked rows are fixed, an unoffered channel has no checkbox", async ({ page }) => {
  const calls = await stubPreferences(page);
  await open(page);
  await expect(page.getByText("Always On", { exact: true })).toBeVisible();
  await expect(page.getByRole("checkbox", { name: "Security notice: Email" })).toBeDisabled();
  await expect(page.getByRole("checkbox", { name: "Budget alert: Email" })).toHaveCount(0);
  await page.getByRole("checkbox", { name: "Approval overdue: Email" }).uncheck();
  await page.getByRole("button", { name: "Save Notifications" }).click();
  await expect(page.getByText("Saved.")).toBeVisible();
  expect(calls.puts).toEqual([{ event: "Approval overdue", body: { in_app: true, email: false } }]);
});

test("one failing PUT leaves the others saved, is named, and keeps its value; Display edits survive", async ({ page }) => {
  const calls = await stubPreferences(page, { failEvent: "Approval overdue" });
  await open(page);
  await page.getByLabel("Dark").check();
  await page.getByRole("checkbox", { name: "Approval requested: Email" }).uncheck();
  await page.getByRole("checkbox", { name: "Approval overdue: Email" }).uncheck();
  await page.getByRole("checkbox", { name: "Budget alert: In the App" }).uncheck();
  await page.getByRole("button", { name: "Save Notifications" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Approval overdue was not saved" })).toBeVisible();
  await expect(page.getByText("2 of 3 saved.")).toBeVisible();
  await expect(page.getByRole("checkbox", { name: "Approval overdue: Email" })).not.toBeChecked();
  await expect(page.getByText("1 unsaved change")).toHaveCount(2); // Display (theme) and the failed row
  expect(calls.puts.map((p) => p.event)).toEqual(["Approval requested", "Approval overdue", "Budget alert"]);
  expect(calls.patches).toHaveLength(0);
});

test("unsaved changes prompt before leaving", async ({ page }) => {
  await stubPreferences(page);
  await open(page);
  await page.getByLabel("Dark").check();
  let asked = "";
  page.once("dialog", (d) => { asked = d.message(); void d.dismiss(); });
  await page.getByRole("link", { name: "Projects" }).first().click();
  expect(asked).toContain("unsaved changes");
  await expect(page).toHaveURL(/\/settings\/preferences$/);
});

test("keyboard only: reach every control, change theme, save, change one notification, save", async ({ page }) => {
  const calls = await stubPreferences(page);
  await open(page);
  await page.getByLabel("Light").focus();
  await page.keyboard.press("ArrowRight"); // Dark
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: /Language and Region/ })).toBeFocused(); // help tip
  await page.getByRole("button", { name: "Save Display" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Saved.")).toBeVisible();
  await page.getByRole("checkbox", { name: "Approval requested: In the App" }).focus();
  await page.keyboard.press("Space");
  await page.getByRole("button", { name: "Save Notifications" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Saved.")).toHaveCount(2);
  expect(calls.patches[0]!.body).toEqual({ theme: "dark" });
  expect(calls.puts).toEqual([{ event: "Approval requested", body: { in_app: false, email: true } }]);
});

test("#notifications scrolls to and focuses the card heading", async ({ page }) => {
  await stubPreferences(page);
  await open(page, "#notifications");
  await expect(page.getByRole("heading", { level: 2, name: /^Notifications/ })).toBeFocused();
});

test("time zone filters by typing, accepts Browser Default, and rejects a name not in the list", async ({ page }) => {
  const calls = await stubPreferences(page, { me: { time_zone: "Asia/Calcutta" } });
  await open(page);
  const zone = page.getByLabel("Time Zone", { exact: true });
  await expect(page.locator("#pref-time_zone-list option")).not.toHaveCount(0);
  await zone.fill("Nowhere/Land");
  await page.getByLabel("Dark").check();
  await page.getByRole("button", { name: "Save Display" }).click();
  await expect(page.getByRole("alert").getByRole("link", { name: /Time Zone: Choose a time zone/ })).toBeVisible();
  expect(calls.patches).toHaveLength(0);
  await zone.fill("Europe/Paris");
  await page.getByRole("button", { name: "Save Display" }).click();
  await expect(page.getByText("Saved.")).toBeVisible();
  expect(calls.patches[0]!.body).toEqual({ theme: "dark", time_zone: "Europe/Paris" });
  await zone.fill("Browser Default");
  await page.getByRole("button", { name: "Save Display" }).click();
  await expect.poll(() => calls.patches.length).toBe(2);
  expect(calls.patches[1]!.body).toEqual({ time_zone: null });
});

test("422 on theme shows the field error, links from the summary, and unique summary ids per card", async ({ page }) => {
  await stubPreferences(page, { reject: [{ field: "body.theme", message: "Theme is not valid." }], failEvent: "Approval overdue" });
  await open(page);
  await page.getByLabel("Dark").check();
  await page.getByRole("button", { name: "Save Display" }).click();
  await expect(page.locator("#pref-theme-error")).toHaveText("Theme is not valid.");
  await expect(page.locator("#pref-theme")).toHaveAttribute("aria-describedby", "pref-theme-error");
  await expect(page.locator("#pref-theme")).toHaveAttribute("aria-invalid", "true");
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  await page.getByRole("link", { name: /Theme: Theme is not valid/ }).click();
  await expect(page.locator("#pref-theme")).toBeFocused();
  await page.getByRole("checkbox", { name: "Approval overdue: Email" }).uncheck();
  await page.getByRole("button", { name: "Save Notifications" }).click();
  await expect(page.getByText("Approval overdue was not saved")).toBeVisible();
  const ids = await page.locator("[id]").evaluateAll((els) => els.map((e) => e.id));
  expect(ids.length).toBe(new Set(ids).size);
  await expect(page.locator("#display-summary")).toBeVisible();
  await expect(page.locator("#notifications-summary")).toBeVisible();
});

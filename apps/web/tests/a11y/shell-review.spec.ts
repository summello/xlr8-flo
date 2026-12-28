import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

import { stubDashboard } from "../e2e/dashboard-fixture";
import { project, stubProjects } from "../e2e/projects-fixture";

// E30-S07: the shared-shell findings of docs/design/ui-review-m7.md, held.
test.beforeEach(async ({ page }) => {
  await stubDashboard(page);
  await page.route("**/api/v1/auth/sessions", route => route.fulfill({ status: 200, contentType: "application/json", body: "[]" }));
});

test("the search button keeps its name when its words are hidden at 375px", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await page.goto("/organization");
  await expect(page.getByRole("button", { name: "Search or run a command" })).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

for (const theme of ["light", "dark"] as const) {
  test(`Administration lists its screens by keyboard, without scrolling sideways, in ${theme}`, async ({ page }) => {
    await page.addInitScript(t => localStorage.setItem("xlr8flo.theme", t), theme);
    await page.setViewportSize({ width: 375, height: 800 });
    await page.goto("/administration");
    const link = page.getByRole("link", { name: "Approval Workflows", exact: true });
    await expect(link).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    await link.focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/admin\/approval-workflows$/);
  });
}

test("no shell address is a heading over an empty page, and an unknown one says so", async ({ page }) => {
  for (const path of ["/organization", "/help/keyboard", "/views/archive"]) {
    await page.goto(path);
    await expect(page.getByRole("main").locator(".unbuilt"), path).not.toBeEmpty();
  }
  await page.goto("/no-such-page");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Page Not Found");
});

test("grid header controls are bare, and 44px below 1024px", async ({ page }) => {
  await stubProjects(page);
  await page.setViewportSize({ width: 768, height: 900 });
  await page.goto("/projects");
  const sort = page.locator(".grid-sort-button").first();
  await expect(sort).toBeVisible();
  await expect(sort).toHaveCSS("border-top-width", "0px");
  await expect(page.locator(".grid-resizer").first()).toHaveCSS("border-top-width", "0px");
  expect((await sort.boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
  expect((await page.locator(".icon-button:visible").first().boundingBox())!.width).toBeGreaterThanOrEqual(43.5);
});

test("the command list is valid when it has nothing to offer", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await page.goto("/organization");
  await expect(page.getByRole("main")).toBeFocused();
  await page.keyboard.press("Control+k");
  await page.getByRole("combobox").fill("~");
  await expect(page.getByText("No permitted commands match.")).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("custom columns do not widen the page", async ({ page }) => {
  const fields = ["a", "b", "c", "d"].map((key, position) => ({ id: `0000000${position}-0000-4000-8000-000000000000`, key, label: key, kind: "money", required: false, position, options: [] }));
  await stubProjects(page, { customFields: fields as never, customValues: [{ id: project.id, values: {} }] });
  await page.setViewportSize({ width: 1440, height: 800 });
  await page.goto("/projects");
  await expect(page.locator("tr[data-grid-row]").first()).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
});

test("a gateway's HTML error page never reaches the person as parser text", async ({ page }) => {
  await page.route("**/api/v1/rfqs?**", route => route.fulfill({ status: 502, contentType: "text/html", body: "<!doctype html>" }));
  await page.goto("/sourcing");
  const alert = page.getByRole("alert").filter({ hasText: "Records could not be loaded." });
  await expect(alert).toBeVisible();
  await expect(alert).not.toContainText("JSON");
});

/** E30-S20: four screens that hid or garbled what they show, and the Amend estimate. */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { poId, stubPo } from "./po-screens-fixture";
import { stubPreferences } from "./preferences-fixture";
import { project, stubProjects } from "./projects-fixture";
import { justificationChange, stubChanges } from "./requisition-changes-fixture";
import { instanceId, lineRow, requisition, reservation, reqId } from "./requisitions-fixture";

const PHONE = { width: 375, height: 800 }, TABLET = { width: 768, height: 1000 }, LAPTOP = { width: 1024, height: 900 }, DESKTOP = { width: 1440, height: 900 };
const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;

/** Anything in a grid row that reaches above or below its row, or beside its own cell. */
const outside = (page: Page) => page.locator(".data-grid tbody tr").evaluateAll(rows => rows.flatMap(row => {
  const box = row.getBoundingClientRect();
  return [...row.querySelectorAll("td")].flatMap(cell => {
    const side = cell.getBoundingClientRect();
    return [...cell.querySelectorAll("*")].filter(el => !el.closest(".visually-hidden")).filter(el => {
      const r = el.getBoundingClientRect();
      return r.height > 0 && (r.top < box.top - 1 || r.bottom > box.bottom + 1 || r.left < side.left - 1 || r.right > side.right + 1);
    }).map(el => `${cell.getAttribute("data-label")}: ${el.textContent}`);
  });
}));

for (const viewport of [LAPTOP, DESKTOP]) {
  test(`purchase orders: nothing leaves its row at ${viewport.width}, in both densities`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await stubPo(page);
    await page.goto("/purchase-orders");
    const grid = page.getByRole("table", { name: "Purchase orders data grid" });
    await expect(grid).toContainText("Address Suppressed");
    for (const density of ["Comfortable", "Compact"]) {
      await page.getByRole("button", { name: density }).click();
      expect(await outside(page)).toEqual([]);
    }
    for (const word of ["Delivered", "Bounced", "Address Suppressed"]) {
      const signal = grid.locator(".sig").filter({ hasText: word });
      await expect(signal).toHaveAttribute("title", (await signal.innerText()).trim());
    }
    // A width the reader set wins: narrower, the words are cut to an ellipsis, not wrapped.
    const resize = page.getByRole("separator", { name: "Resize Sent column" });
    const before = (await grid.locator('td[data-label="Sent"]').first().boundingBox())!.width;
    await resize.focus();
    for (let i = 0; i < 12; i++) await page.keyboard.press("ArrowLeft");
    await expect.poll(async () => (await grid.locator('td[data-label="Sent"]').first().boundingBox())!.width).toBeLessThan(before);
    expect(await outside(page)).toEqual([]);
  });

  test(`projects: a long owner stays in the row at ${viewport.width}; no id shows`, async ({ page }) => {
    await page.setViewportSize(viewport);
    const nameless = { ...project, id: "99999999-9999-4999-8999-999999999999", number: "PRJ-0002", name: "No people", bu_id: "88888888-8888-4888-8888-888888888888", bu_name: null, owner_name: null, owner_email: null };
    await stubProjects(page, { rows: [project, nameless] });
    await page.goto("/projects");
    const grid = page.getByRole("table", { name: "Projects data grid" });
    await expect(grid).toContainText(project.owner_email!);
    for (const density of ["Comfortable", "Compact"]) {
      await page.getByRole("button", { name: density }).click();
      expect(await outside(page)).toEqual([]);
    }
    await expect(grid.locator('td[data-label="Owner"]').nth(1)).toHaveText("Not available");
    await expect(grid.locator('td[data-label="BU / OU"]').nth(1)).toHaveText("Not available");
    expect(await page.locator("main").innerText()).not.toMatch(UUID);
    for (const [row, words] of [[0, project.owner_email!], [1, "Not available"]] as const) {
      await grid.locator("tbody tr").nth(row).locator("td").first().focus();
      await page.keyboard.press("Enter");
      const sheet = page.getByRole("dialog");
      await expect(sheet).toContainText(words);
      expect(await sheet.innerText()).not.toMatch(UUID);
      await page.keyboard.press("Escape");
      await expect(sheet).toHaveCount(0);
    }
    await page.getByLabel("Group by").selectOption("bu");
    await expect(grid.locator(".project-group-start").filter({ hasText: "Not available" })).toHaveCount(1);
    expect(await page.locator("main").innerText()).not.toMatch(UUID);
  });
}

for (const viewport of [PHONE, DESKTOP]) {
  test(`preferences: each theme radio sits directly before its words at ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await stubPreferences(page);
    await page.goto("/settings/preferences");
    await expect(page.getByRole("radio", { name: "Light" })).toBeVisible();
    const choices = await page.locator(".preferences-choice").evaluateAll(labels => labels.map(label => {
      const radio = label.querySelector("input")!.getBoundingClientRect();
      const range = document.createRange();
      range.selectNodeContents(label);
      range.setStartAfter(label.querySelector("input")!);
      const words = [...range.getClientRects()].filter(r => r.width > 0);
      const probe = label.appendChild(document.createElement("span"));
      probe.style.cssText = "position:absolute;width:var(--space-3)";
      const space = probe.getBoundingClientRect().width;
      probe.remove();
      return { radio: radio.width, lines: words.length, overlap: Math.min(radio.bottom, words[0]!.bottom) - Math.max(radio.top, words[0]!.top), gap: words.at(-1)!.left - radio.right, space, height: label.getBoundingClientRect().height };
    }));
    expect(choices).toHaveLength(3);
    for (const c of choices) {
      expect(c.radio).toBeLessThan(30);
      expect(c.overlap).toBeGreaterThan(0);
      expect(c.gap).toBeGreaterThanOrEqual(0);
      expect(c.gap).toBeLessThanOrEqual(c.space);
      if (viewport.width < 1024) expect(c.height).toBeGreaterThanOrEqual(43.9);
    }
    await page.getByRole("radio", { name: "Match System" }).focus();
    await page.keyboard.press("ArrowUp");
    const dark = page.getByRole("radio", { name: "Dark" });
    await expect(dark).toBeChecked();
    await expect(dark).toBeFocused();
    expect(await dark.evaluate(el => getComputedStyle(el).outlineStyle)).not.toBe("none");
    for (const name of ["Save Display", "Save Notifications"]) await expect(page.getByRole("button", { name })).toHaveCSS("border-top-width", "1px");
  });
}

test("preferences: Try Again is drawn as a button", async ({ page }) => {
  await stubPreferences(page);
  await page.route("**/api/v1/me/notification-preferences", route => route.fulfill({ status: 503, json: {} }));
  await page.goto("/settings/preferences");
  await expect(page.getByRole("button", { name: "Try Again" })).toHaveCSS("border-top-width", "1px");
});

test("vendor copy at phone width names every number and does not scroll sideways", async ({ page }) => {
  await page.setViewportSize(PHONE);
  await stubPo(page);
  await page.goto(`/purchase-orders/${poId}/vendor-copy`);
  await expect(page.locator(".po-lines tbody tr")).toHaveCount(1);
  const cells = await page.locator(".po-lines td[data-numeric]").evaluateAll(tds => tds.map(td => ({ label: getComputedStyle(td, "::before").content, align: getComputedStyle(td).textAlign })));
  expect(cells.map(c => c.label)).toEqual(["#", "Qty", "Unit price", "Price", "Tax", "Freight", "Total"].map(h => `"${h}"`));
  expect(cells.map(c => c.align)).toEqual(Array(7).fill("start"));
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

const amend = async (page: Page) => {
  const row = requisition({ status: "sourcing_in_progress", estimate: "20.0000", reservation: reservation("20.0000"), approval: { instance_id: instanceId, status: "approved" }, version: 5 });
  await stubChanges(page, { row, lines: [lineRow(1)], changes: { ...justificationChange, to: "amendment", routing: "not_applicable" } });
  await page.goto(`/requisitions/${reqId}`);
  await page.getByRole("link", { name: "Amend" }).click();
  await expect(page.getByRole("heading", { name: "Amendment Details" })).toBeVisible();
};

test("amend shows the estimate as money", async ({ page }) => {
  await amend(page);
  const card = page.getByRole("region", { name: "Estimate", exact: true });
  await expect(card).toContainText(/20\.00\s*USD/);
  await expect(card).not.toContainText("20.0000");
});

const SCREENS: [string, (page: Page) => Promise<void>][] = [
  ["purchase orders", async page => { await stubPo(page); await page.goto("/purchase-orders"); await expect(page.getByRole("main")).toContainText("PO-0009"); }],
  ["projects", async page => { await stubProjects(page); await page.goto("/projects"); await expect(page.getByRole("main")).toContainText(project.owner_email!); }],
  ["preferences", async page => { await stubPreferences(page); await page.goto("/settings/preferences"); await expect(page.getByRole("radio", { name: "Light" })).toBeVisible(); }],
  ["vendor copy", async page => { await stubPo(page); await page.goto(`/purchase-orders/${poId}/vendor-copy`); await expect(page.getByText("Never sent to the vendor")).toBeVisible(); }],
  ["amend", amend],
];
for (const theme of ["light", "dark"] as const) for (const [name, open] of SCREENS) for (const viewport of [PHONE, TABLET]) {
  test(`axe: ${name} at ${viewport.width} in ${theme}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await page.addInitScript(t => localStorage.setItem("xlr8flo.theme", t), theme);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await open(page);
    // Waiting for the theme's transitions stalled on CI, so finish them, until ten frames pass without one.
    await page.evaluate(async () => {
      for (let quiet = 0; quiet < 10; quiet++) {
        for (const a of document.getAnimations()) if (a.effect?.getTiming().iterations !== Infinity) { a.finish(); quiet = 0; }
        await new Promise(requestAnimationFrame);
      }
    });
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

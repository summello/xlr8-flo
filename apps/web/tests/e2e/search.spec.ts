import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { keyboardFocus } from "./helpers";

const uuid = (n: number) => `${n}${n}${n}${n}${n}${n}${n}${n}-1111-4111-8111-111111111111`;
const group = (type: string, hit: [number, string, string, string] | null, more = false) => ({
  type,
  more,
  hits: hit ? [{ id: uuid(hit[0]), number: hit[1], label: hit[2], status: hit[3] }] : [],
});
const everyType = [
  group("project", [1, "PRJ-0001", "Plant renewal", "active"]),
  group("requisition", [2, "REQ-0001", "Pump set", "sourced"]),
  group("rfq", [3, "RFQ-0001", "Pump tender", "published"]),
  group("purchase_order", [4, "PO-0001", "Pump order", "issued"], true),
  group("vendor", [5, "VEN-0001", "Acme Pumps", "active"]),
];
const noHits = ["project", "requisition", "rfq", "purchase_order", "vendor"].map((type) => group(type, null));
const onlyOrder = noHits.map((empty) => (empty.type === "purchase_order" ? everyType[3]! : empty));

async function stubSearch(page: Page, reply: ReturnType<typeof group>[] | 429) {
  const requests: URL[] = [];
  await page.route("**/api/v1/auth/sessions", (route) => route.fulfill({ status: 200, contentType: "application/json", body: "[]" }));
  await page.route("**/api/v1/search?*", (route) => {
    const url = new URL(route.request().url());
    requests.push(url);
    return reply === 429
      ? route.fulfill({ status: 429, headers: { "Retry-After": "12" }, contentType: "application/problem+json", body: JSON.stringify({ status: 429 }) })
      : route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ q: url.searchParams.get("q"), groups: reply }) });
  });
  return requests;
}

async function openPalette(page: Page) {
  await page.goto("/");
  await page.locator(".app-shell").waitFor();
  await page.keyboard.press("Control+k");
  return page.getByRole("dialog", { name: "Command menu" });
}

test("keyboard only: palette record hits, ArrowDown, Enter opens the detail route", async ({ page }) => {
  const requests = await stubSearch(page, everyType);
  const dialog = await openPalette(page);
  await page.keyboard.type("00");
  const first = dialog.getByRole("option", { name: "PRJ-0001 Plant renewal" });
  await expect(first).toHaveAttribute("aria-selected", "true");
  expect(requests.at(-1)?.searchParams.get("limit")).toBe("5");
  await page.keyboard.press("ArrowDown");
  await expect(dialog.getByRole("option", { name: "REQ-0001 Pump set" })).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`/requisitions/${uuid(2)}$`));
});

test("type a number, Enter opens the purchase order", async ({ page }) => {
  await stubSearch(page, onlyOrder);
  const dialog = await openPalette(page);
  await page.keyboard.type("PO00");
  await expect(dialog.getByRole("option", { name: "PO-0001 Pump order" })).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`/purchase-orders/${uuid(4)}$`));
});

test("See all results opens the results page with five headed groups, reachable by Tab in order", async ({ page }) => {
  const requests = await stubSearch(page, everyType);
  const dialog = await openPalette(page);
  await page.keyboard.type("00");
  await dialog.getByRole("option", { name: 'See all results for "00"' }).click();
  await expect(page).toHaveURL(/\/search\?q=00$/);
  await expect(page.getByRole("heading", { level: 1, name: "Search" })).toBeVisible();
  await expect(page.locator(".search-page h2")).toHaveText(["Projects", "Requisitions", "RFQs", "Purchase orders", "Vendors"]);
  await expect(page.getByText("More matches. Refine your search.")).toHaveCount(1);
  expect(requests.at(-1)?.searchParams.get("limit")).toBe("10");

  const field = page.getByRole("searchbox", { name: "Search records" });
  await expect(field).toHaveValue("00");
  await field.focus();
  await page.keyboard.press("Shift+Tab");
  await keyboardFocus(page, field);
  for (const link of await page.locator(".search-hit").all()) {
    await page.keyboard.press("Tab");
    await expect(link).toBeFocused();
  }
  await expect(page.locator(".search-hit")).toHaveCount(5);

  await field.fill("pump");
  await expect(page).toHaveURL(/\/search\?q=pump$/);
});

test("palette navigation while already on the results page re-reads the query and keeps focus", async ({ page }) => {
  await stubSearch(page, everyType);
  await page.goto("/search?q=00");
  await expect(page.locator(".search-hit")).toHaveCount(5);
  await page.keyboard.press("Control+k");
  await page.keyboard.type("pump");
  await page.getByRole("option", { name: 'See all results for "pump"' }).click();
  const field = page.getByRole("searchbox", { name: "Search records" });
  await expect(field).toHaveValue("pump");
  await expect(field).toBeFocused();
});

test("no visible records reads as no match, never as an error", async ({ page }) => {
  await stubSearch(page, noHits);
  await page.goto("/search?q=zz");
  await expect(page.getByText('No records match "zz".', { exact: true })).toBeVisible();
  await expect(page.locator(".search-page h2")).toHaveCount(0);
  await page.getByRole("searchbox", { name: "Search records" }).fill("z");
  await expect(page.getByText("Type at least 2 characters.")).toBeVisible();
});

test("429 shows the retry message, keeps the query, and Actions still filter", async ({ page }) => {
  await stubSearch(page, 429);
  await page.goto("/search?q=PO00");
  await expect(page.getByText("Too many searches. Try again in 12 s.")).toBeVisible();
  await expect(page.getByRole("searchbox", { name: "Search records" })).toHaveValue("PO00");
  await page.keyboard.press("Control+k");
  const dialog = page.getByRole("dialog", { name: "Command menu" });
  await page.keyboard.type("create");
  await expect(dialog.getByText("Too many searches. Try again in 12 s.")).toBeVisible();
  await expect(dialog.getByRole("option", { name: /Create project/ })).toHaveAttribute("aria-selected", "true");
  // The notice is a status, which a listbox may not hold (4.1.2).
  expect((await new AxeBuilder({ page }).include("[role=dialog]").analyze()).violations.map((v) => v.id)).toEqual([]);
});

for (const theme of ["light", "dark"] as const) {
  for (const [name, reply] of [["results", everyType], ["empty", noHits]] as const) {
    test(`/search ${name} passes axe in ${theme} theme`, async ({ page }) => {
      await page.addInitScript((selected) => localStorage.setItem("xlr8flo.theme", selected), theme);
      await stubSearch(page, [...reply]);
      await page.goto("/search?q=00");
      await expect(reply === everyType ? page.locator(".search-hit").first() : page.getByText('No records match "00".')).toBeVisible();
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    });
  }
}

for (const width of [375, 768, 1024, 1440]) {
  test(`/search has no horizontal scroll at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await stubSearch(page, everyType);
    await page.goto("/search?q=00");
    await expect(page.locator(".search-hit")).toHaveCount(5);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    if (width < 1024) {
      const heights = await page.locator(".search-hit, .search-field input").evaluateAll((nodes) => nodes.map((node) => node.getBoundingClientRect().height));
      expect(heights.every((height) => height >= 43.99)).toBe(true);
    }
  });
}

// 4.1.3: the menu's live regions give a count only when the records were searched and have answered.
const liveText = (page: Page) => page.getByRole("dialog", { name: "Command menu" }).locator('[aria-live], [role="status"], [role="alert"]').allTextContents().then((all) => all.join("|"));
const COUNT = /\d+ results?/;

test("no result count while the search is held open; the true count once it settles", async ({ page }) => {
  await stubSearch(page, everyType);
  let release = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/api/v1/search?*", async (route) => { await held; await route.fallback(); });
  const dialog = await openPalette(page);
  await expect.poll(() => liveText(page)).toMatch(COUNT); // empty query keeps its count
  await page.keyboard.type("00");
  await expect(dialog.getByText("Searching records…")).toBeVisible();
  expect(await liveText(page)).not.toMatch(COUNT);
  await expect(dialog.getByText("Hold Alt for destructive commands.")).toBeVisible();
  release();
  await expect(dialog.getByRole("option", { name: "PRJ-0001 Plant renewal" })).toBeVisible();
  const listed = (await dialog.getByRole("option").count()) - 1; // "See all results" is not a result
  await expect.poll(() => liveText(page)).toContain(`${listed} results.`);
});

test("one character gives no count, and no match at all counts 0", async ({ page }) => {
  await stubSearch(page, noHits);
  const dialog = await openPalette(page);
  await page.keyboard.type("z");
  await expect(dialog.getByText("Hold Alt for destructive commands.")).toBeVisible();
  expect(await liveText(page)).not.toMatch(COUNT);
  await page.keyboard.type("zqxj");
  await expect.poll(() => liveText(page)).toContain("0 results.");
});

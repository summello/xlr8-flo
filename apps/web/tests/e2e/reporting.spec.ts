import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Locator, type Page } from "@playwright/test";
import { formatDate, formatMonth } from "../../src/lib/format";
import { formatMoney } from "../../src/lib/money";
import { stubDashboard } from "./dashboard-fixture";
import { projectId } from "./projects-fixture";
import { at, buId, exportDetail, exportRow, kpiValues, months, rate, reportProjectId, stubReporting, tooManyDetail, whole } from "./reporting-fixture";

const buckets = ["allocated", "reserved", "committed", "actual", "available"] as const;
const chart = (page: Page) => page.getByRole("figure", { name: "Movement Over Time" });
const bodyRows = (page: Page) => chart(page).locator("tbody tr");
const squash = (text: string) => text.replaceAll(/\s/g, "");

test("happy path: six governed cards, conversion note and definitions", async ({ page }) => {
  await stubReporting(page); await page.goto("/reporting");
  const cards = page.locator(".dashboard-kpi");
  await expect(cards).toHaveCount(6);
  await expect(page.locator(".dashboard-kpi-label")).toHaveText(["Allocated", "Reserved", "Committed", "Actual", "Available", "Utilization"]);
  for (const [i, bucket] of buckets.entries()) {
    const text = squash((await cards.nth(i).textContent())!);
    expect(text).toContain(squash(formatMoney(kpiValues[`budget.${bucket}`]!, "USD")));
    expect(text).toContain("USD");
  }
  await expect(cards.nth(5)).toContainText("60%");
  await expect(page.getByText(`EUR amounts converted to USD at the ECB rate of ${formatDate(rate.effective_date)} (${rate.rate}).`)).toBeVisible();
  await page.getByText("About these figures").click();
  await expect(page.locator(".reporting-about section")).toHaveCount(6);
});

test("chart points and table cells equal the served buckets", async ({ page }) => {
  await stubReporting(page); await page.goto("/reporting");
  await expect(bodyRows(page)).toHaveCount(12);
  for (const name of ["committed", "actual"]) {
    const points = await chart(page).locator(`polyline[data-series="${name}"]`).getAttribute("points");
    expect(points!.trim().split(" ")).toHaveLength(12);
  }
  await expect(chart(page).locator("polyline")).toHaveCount(2);
  const cells = await bodyRows(page).locator(".chart-table-value").evaluateAll(nodes => nodes.map(node => `${node.getAttribute("data-value")} ${node.getAttribute("data-currency")}`));
  expect(cells).toEqual(months.flatMap(month => buckets.map(bucket => `${month[bucket]} USD`)));
  await expect(bodyRows(page).nth(1).locator(".project-money[data-zero]")).toHaveCount(5);
  const negative = bodyRows(page).nth(2).locator("td").nth(2).locator(".project-money");
  await expect(negative).toHaveAttribute("data-negative", "true");
  await expect(negative).toContainText("(");
});

test("the largest actual movement is the greatest served value, not the greatest magnitude", async ({ page }) => {
  await stubReporting(page);
  const buckets = months.map((month, i) => ({ ...month, actual: i === 0 ? "-100.0000" : i === 2 ? "50.0000" : "0.0000" }));
  await page.route("**/api/v1/reporting/time-series?*", route => route.fulfill({ json: { scope: { kind: "organization", id: null }, grain: "month", period: "fiscal_year", range: { from: "2026-04-01", to: "2027-03-31" }, as_of: "2026-12-07", currency: "USD", buckets, fx: [], summary: { summary: "ledger_day", status: "current", as_of: at, refreshed_at: at, last_attempt_at: at, last_attempt: "ok" } } }));
  await page.goto("/reporting");
  await expect(chart(page).locator("figcaption")).toContainText(`Largest actual movement: ${formatMonth("2026-06-01")}, ${formatMoney("50.0000", "USD")}`);
});

test("the whole-period row is served, not summed", async ({ page }) => {
  const fixture = await stubReporting(page); await page.goto("/reporting");
  await expect(chart(page).locator("tfoot td").nth(4)).toHaveAttribute("data-value", whole.actual);
  await expect(chart(page).getByText("periods may not add up exactly to the whole period")).toBeVisible();
  expect(fixture.requests.some(r => r.query.get("grain") === "range")).toBe(true);
});

test("customise: grain goes in the URL, the legend hides a line and Back restores", async ({ page }) => {
  const fixture = await stubReporting(page); await page.goto("/reporting");
  await expect(bodyRows(page)).toHaveCount(12);
  fixture.requests.length = 0;
  await chart(page).getByLabel("Grain", { exact: true }).selectOption("quarter");
  await expect(page).toHaveURL(/\/reporting\?grain=quarter&period=fiscal_year$/);
  await expect(bodyRows(page)).toHaveCount(4);
  await expect(chart(page).locator("tfoot tr")).toHaveCount(1);
  expect(fixture.requests.map(r => r.query.get("grain")).sort()).toEqual(["quarter", "range"]);
  const reserved = chart(page).getByRole("button", { name: "reserved", exact: true });
  await reserved.click();
  await expect(reserved).toHaveAttribute("aria-pressed", "true");
  await expect(chart(page).locator('polyline[data-series="reserved"]')).toHaveCount(1);
  await reserved.click();
  await expect(reserved).toHaveAttribute("aria-pressed", "false");
  await expect(chart(page).locator('polyline[data-series="reserved"]')).toHaveCount(0);
  await expect(chart(page).getByRole("columnheader", { name: "Reserved" })).toBeVisible();
  await page.goBack();
  await expect(bodyRows(page)).toHaveCount(12);
});

test("range: required dates, a server 422 is a field error and nothing is lost", async ({ page }) => {
  const fixture = await stubReporting(page); await page.goto("/reporting");
  await expect(bodyRows(page)).toHaveCount(12);
  await chart(page).getByLabel("Period", { exact: true }).selectOption("range");
  const from = chart(page).getByLabel(/^From/), to = chart(page).getByLabel(/^To/);
  await expect(from).toHaveAttribute("required", "");
  await expect(to).toHaveAttribute("required", "");
  await expect(chart(page).locator(".rq-need")).toHaveCount(2);
  await from.fill("2026-06-01"); await to.fill("2026-05-01");
  await chart(page).getByRole("button", { name: "Apply" }).click();
  await expect(chart(page).locator(".field-error")).toHaveText("Supply from and to with to on or after from.");
  await expect(to).toHaveAttribute("aria-invalid", "true");
  await expect(from).toHaveValue("2026-06-01");
  await expect(to).toHaveValue("2026-05-01");
  await expect(bodyRows(page)).toHaveCount(12);
  expect(fixture.requests.some(r => r.query.get("from") === "2026-06-01")).toBe(true);
});

test("drill: organisation to unit to project, with server paging", async ({ page }) => {
  const fixture = await stubReporting(page); await page.goto("/reporting");
  await expect(page.getByRole("img", { name: "Allocated and Actual by Business Unit" })).toBeVisible();
  const units = page.getByRole("table", { name: "Business Units" });
  await expect(units.getByRole("row", { name: /Field Operations/ })).toContainText("No budget yet");
  await expect(units.getByRole("row", { name: /Field Operations/ })).toContainText("Inactive");
  await page.getByRole("button", { name: "Next page" }).click();
  await expect(page).toHaveURL(/cursor=page-2/);
  await expect(page.getByRole("button", { name: "Next page" })).toHaveCount(0);
  const drills = () => fixture.requests.filter(r => r.path === "/api/v1/reporting/drill");
  expect(drills().at(-1)!.query.get("cursor")).toBe("page-2");
  await page.getByRole("button", { name: "First page" }).click();
  await expect(page.getByRole("button", { name: "Next page" })).toBeVisible();
  expect(drills().at(-1)!.query.has("cursor")).toBe(false);
  await units.getByRole("link", { name: "INFRA Infrastructure" }).first().click();
  await expect(page).toHaveURL(new RegExp(`/reporting/units/${buId}$`));
  await expect(page.getByRole("heading", { name: "INFRA Infrastructure" })).toBeVisible();
  await expect(page.getByText("Child units are reported on their own and are not part of this unit's figures.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Up" })).toHaveAttribute("href", "/reporting");
  await page.getByRole("link", { name: "PRJ-0007 Plant renewal" }).click();
  await expect(page).toHaveURL(new RegExp(`/reporting/projects/${reportProjectId}$`));
  await expect(page.getByRole("table", { name: "This Project" })).toContainText(formatMoney("1000.0000", "USD"));
  await expect(page.getByRole("table", { name: "Sub-Projects" })).toContainText("PRJ-0008 Cooling");
  await expect(chart(page).getByText("This project's own movements.")).toBeVisible();
  await expect(page.locator(".dashboard-kpi")).toHaveCount(6);
  await expect(page.getByText("amounts converted to")).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Project dashboard" })).toHaveAttribute("href", `/projects/${reportProjectId}/dashboard`);
});

test("a stale cursor returns to the first page and says so", async ({ page }) => {
  await stubReporting(page); await page.goto("/reporting?cursor=gone");
  await expect(page.getByText("The page list changed. Showing the first page.")).toBeVisible();
  await expect(page.getByRole("table", { name: "Business Units" })).toBeVisible();
  await expect(page).not.toHaveURL(/cursor=/);
  // What else the address said is kept.
  await page.goto("/reporting?grain=quarter&cursor=gone");
  await expect(page.getByText("The page list changed. Showing the first page.")).toBeVisible();
  await expect(page).toHaveURL(/\/reporting\?grain=quarter&period=fiscal_year$/);
});

test("absent, never zero", async ({ page }) => {
  await stubReporting(page, { denyCode: "budget.reserved" }); await page.goto("/reporting");
  await expect(page.locator(".dashboard-kpi")).toHaveCount(5);
  await expect(page.locator(".dashboard-kpis")).not.toContainText("Reserved");
});

test("no organisation grant: the sentence, no card and no skeleton", async ({ page }) => {
  await stubReporting(page, { denyDefinitions: true }); await page.goto("/reporting");
  await expect(page.getByText("needs a reporting grant for the whole organisation")).toBeVisible();
  await expect(page.locator(".dashboard-kpi, .dashboard-kpi-skeleton")).toHaveCount(0);
  await expect(page.locator(".dashboard svg, .dashboard table")).toHaveCount(0);
  await expect(page.getByRole("link", { name: "See figures for your projects" })).toHaveAttribute("href", "/reporting/mine");
});

for (const [status, sentence] of [[404, "This report is not available. It does not exist, or you do not have access to it."], [403, "Your role does not include reporting for this unit."]] as const) {
  test(`unit page access ${status}`, async ({ page }) => {
    await stubReporting(page, { unitError: status }); await page.goto(`/reporting/units/${buId}`);
    await expect(page.getByText(sentence)).toBeVisible();
    await expect(page.locator(".dashboard-kpi, .dashboard table, .dashboard svg")).toHaveCount(0);
  });
}

for (const [status, copy] of [["stale", "Newer entries exist; an update is coming."], ["failed", "The last refresh failed, so these figures are from that time."], ["never", "Figures appear after the first summary refresh."]] as const) {
  test(`freshness ${status}`, async ({ page }) => {
    await stubReporting(page, { status }); await page.goto("/reporting");
    const line = chart(page).locator(".reporting-freshness");
    await expect(line).toContainText(copy);
    await expect(line).toHaveAttribute("data-tone", status);
    await expect(line.locator("svg")).toHaveCount(1);
    await expect(chart(page).locator(".reporting-trend")).toHaveCount(status === "never" ? 0 : 1);
    await expect(chart(page).locator("table")).toHaveCount(status === "never" ? 0 : 1);
  });
}

test("errors keep the server detail and offer Retry per panel", async ({ page }) => {
  const fixture = await stubReporting(page, { baseUnset: true }); await page.goto("/reporting");
  await expect(page.getByRole("alert").filter({ hasText: "Set the organisation base currency first." })).toHaveCount(2);
  await expect(page.getByRole("table", { name: "Business Units" })).toBeVisible();
  fixture.requests.length = 0;
  await chart(page).getByRole("button", { name: "Retry" }).click();
  await expect.poll(() => fixture.requests.filter(r => r.path.endsWith("/time-series")).length).toBe(2);
  fixture.baseUnset = false;
  await page.getByRole("button", { name: "Retry" }).first().click();
  await expect(page.locator(".dashboard-kpi")).toHaveCount(6);
  await expect(page.locator(":focus")).toHaveCount(1);
});

test("a large series is paged in the table", async ({ page }) => {
  await stubReporting(page, { weeks: true }); await page.goto("/reporting?grain=week");
  await expect(bodyRows(page)).toHaveCount(50);
  await expect(page.getByText("Rows 1–50 of 1045")).toBeVisible();
  await page.getByRole("button", { name: "Next rows" }).click();
  await expect(page.getByText("Rows 51–100 of 1045")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("usable within 3 s with 600 ms routes, values requested in parallel", async ({ page }) => {
  const fixture = await stubReporting(page, { delayMs: 600 }); await page.goto("/reporting");
  await expect(page.locator(".dashboard-kpi")).toHaveCount(6);
  await expect(chart(page).locator("polyline").first()).toBeVisible();
  expect(await page.evaluate(() => performance.now())).toBeLessThan(3000);
  const values = fixture.requests.filter(r => r.path.endsWith("/values"));
  expect(values).toHaveLength(6);
  expect(Math.max(...values.map(r => r.start))).toBeLessThan(Math.min(...values.map(r => r.end)));
});

async function tabTo(page: Page, target: Locator) {
  for (let i = 0; i < 150; i++) {
    if (await target.evaluate(node => document.activeElement === node).catch(() => false)) return;
    await page.keyboard.press("Tab");
    expect(await page.evaluate(() => { const node = document.activeElement!; return node === document.body || (node.matches(":focus-visible") && getComputedStyle(node).outlineStyle !== "none"); })).toBe(true);
  }
  throw new Error("Never reached by keyboard");
}

test("keyboard only: change grain, step periods, open a unit", async ({ page }) => {
  await stubReporting(page); await page.goto("/reporting");
  await expect(page.getByRole("table", { name: "Business Units" })).toBeVisible();
  const grain = chart(page).getByLabel("Grain", { exact: true });
  await tabTo(page, grain);
  await page.keyboard.press("q");
  await expect(bodyRows(page)).toHaveCount(4);
  await expect(grain).toBeFocused();
  await tabTo(page, chart(page).getByRole("button", { name: "Next period" }));
  await page.keyboard.press("Enter");
  await expect(chart(page).getByRole("status")).toContainText("FY2027 Q2");
  await tabTo(page, page.getByRole("table", { name: "Business Units" }).getByRole("link").first());
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`/reporting/units/${buId}$`));
  await expect(page.getByRole("table", { name: "Projects" })).toBeVisible();
  // The shell moves focus to main one frame after the route changes.
  await expect(page.locator(":focus")).toHaveCount(1);
});

for (const theme of ["light", "dark"]) for (const [name, route] of [["organisation", "/reporting"], ["unit", `/reporting/units/${buId}`], ["project", `/reporting/projects/${reportProjectId}`], ["help open", "/reporting"]] as const) {
  test(`${name} passes axe in ${theme} with reduced motion`, async ({ page }) => {
    await stubReporting(page); await page.addInitScript(value => localStorage.setItem("xlr8flo.theme", value), theme);
    await page.emulateMedia({ reducedMotion: "reduce" }); await page.goto(route);
    await expect(page.locator(".reporting-tables table").first()).toBeVisible();
    if (name === "help open") {
      // Scroll first: a click that scrolls the trigger into view fires a scroll event after the bubble opens, and HelpTip closes on scroll.
      const grain = page.getByRole("button", { name: "About Grain" }); await grain.scrollIntoViewIfNeeded(); await page.evaluate(() => new Promise(requestAnimationFrame)); await grain.click(); await expect(page.locator(".help-bubble").getByRole("status")).toBeVisible(); }
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

const orgView = { id: "org-view", name: "Org by year", target: { kind: "organization" }, grain: "year", period: "ytd" };
const unitView = { id: "unit-view", name: "Infra weekly", target: { kind: "unit", id: buId }, grain: "week", period: "fiscal_year" };
const picker = (page: Page) => page.getByRole("combobox", { name: "Saved view" });
const viewName = (page: Page) => page.getByRole("textbox", { name: "View name" });
const saveButton = (page: Page) => page.getByRole("button", { name: "Save view" });
const remove = (page: Page) => page.getByRole("button", { name: "Delete selected personal view" });
const viewsPath = "PUT /api/v1/me/grid-preferences/reporting.views";

test("saved views: save the cut as a pointer, then delete, writing only the preference", async ({ page, baseURL }) => {
  await page.context().addCookies([{ name: "flo_csrf", value: "test-csrf", url: baseURL! }]);
  const fixture = await stubReporting(page); await page.goto("/reporting?cursor=page-2");
  await chart(page).getByLabel("Grain", { exact: true }).selectOption("quarter");
  await viewName(page).fill("Quarterly org");
  await saveButton(page).click();
  await expect(picker(page).locator("option")).toHaveText(["Current settings", "Quarterly org"]);
  await expect(viewName(page)).toHaveValue("");
  expect(fixture.puts).toHaveLength(1);
  expect(fixture.puts[0]!.views).toEqual([{ id: expect.stringMatching(/^[0-9a-f-]{36}$/), name: "Quarterly org", target: { kind: "organization" }, grain: "quarter", period: "fiscal_year" }]);
  expect(fixture.puts[0]!.csrf).toBe("test-csrf");
  await picker(page).selectOption({ label: "Quarterly org" });
  await remove(page).click();
  await expect(picker(page).locator("option")).toHaveText(["Current settings"]);
  expect(fixture.writes).toEqual([viewsPath, viewsPath]);
});

test("saved views: delete removes only the selected view", async ({ page }) => {
  const fixture = await stubReporting(page, { views: [orgView, unitView] }); await page.goto("/reporting");
  await picker(page).selectOption({ label: orgView.name });
  await remove(page).click();
  await expect(picker(page)).toHaveValue("");
  await expect(picker(page).locator("option")).toHaveText(["Current settings", unitView.name]);
  expect(fixture.puts.map(put => put.views)).toEqual([[unitView]]);
});

test("saved views: a failed delete keeps the list and the selection", async ({ page }) => {
  await stubReporting(page, { views: [orgView], putError: true }); await page.goto("/reporting");
  await picker(page).selectOption({ label: orgView.name });
  await remove(page).click();
  await expect(page.getByRole("alert")).toHaveText("This view was not deleted. Try again. Your report is unchanged.");
  await expect(picker(page)).toHaveValue(orgView.id);
});

test("saved views: apply opens the unit with its grain, and Back returns", async ({ page }) => {
  const fixture = await stubReporting(page, { views: [unitView, orgView] }); await page.goto("/reporting");
  await picker(page).selectOption({ label: unitView.name });
  await expect(page).toHaveURL(new RegExp(`/reporting/units/${buId}\\?grain=week&period=fiscal_year$`));
  await expect(page.getByRole("table", { name: "Projects" })).toBeVisible();
  expect(fixture.requests.some(r => r.path.endsWith("/time-series") && r.query.get("unit_id") === buId && r.query.get("grain") === "week")).toBe(true);
  await page.goBack();
  await expect(page).toHaveURL(/\/reporting$/);
});

for (const [status, sentence] of [[404, "This report is not available."], [403, "Your role does not include reporting for this unit."]] as const) {
  test(`saved views never widen access: ${status}`, async ({ page }) => {
    await stubReporting(page, { views: [unitView], unitError: status }); await page.goto("/reporting");
    await picker(page).selectOption({ label: unitView.name });
    await expect(page.getByText(sentence)).toBeVisible();
    await expect(page.locator(".dashboard-kpi, .dashboard table, .dashboard svg")).toHaveCount(0);
  });
}

test("saved views: a malformed view is dropped and never navigated to", async ({ page }) => {
  await stubReporting(page, { views: [{ ...orgView, href: "/admin" }, { ...orgView, id: "x", target: { kind: "unit", id: "../../admin" } }, { ...orgView, id: "y", name: 7 }] });
  const visited: string[] = [];
  page.on("framenavigated", frame => visited.push(frame.url()));
  await page.goto("/reporting");
  await expect(picker(page).locator("option")).toHaveText(["Current settings", orgView.name]);
  await picker(page).selectOption({ label: orgView.name });
  await expect(page).toHaveURL(/\/reporting\?grain=year&period=ytd$/);
  expect(visited.filter(url => url.includes("admin"))).toEqual([]);
});

test("saved views: a failed load never overwrites, and Retry restores focus", async ({ page }) => {
  const fixture = await stubReporting(page, { views: [orgView], viewsError: true }); await page.goto("/reporting");
  await expect(page.getByRole("alert")).toHaveText("Saved views could not be loaded. Your report is unaffected.");
  await viewName(page).fill("Mine");
  await saveButton(page).click();
  await expect(page.getByRole("alert")).toContainText("Saved views have not loaded, so this view was not saved.");
  await expect(viewName(page)).toHaveValue("Mine");
  expect(fixture.puts).toEqual([]);
  fixture.viewsError = false;
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(picker(page).locator("option")).toHaveText(["Current settings", orgView.name]);
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(picker(page)).toBeFocused();
});

test("saved views: a failed save keeps the name, the list and the report", async ({ page }) => {
  await stubReporting(page, { views: [orgView], putError: true }); await page.goto("/reporting");
  await expect(picker(page).locator("option")).toHaveCount(2);
  await viewName(page).fill("Mine");
  await saveButton(page).click();
  await expect(page.getByRole("alert")).toContainText("This view was not saved. You can keep up to 50 saved views");
  await expect(viewName(page)).toHaveValue("Mine");
  await expect(picker(page).locator("option")).toHaveCount(2);
  await expect(page.locator(".dashboard-kpi")).toHaveCount(6);
  await expect(chart(page).locator("polyline").first()).toBeVisible();
});

test("saved views: keyboard only save and open", async ({ page }) => {
  const fixture = await stubReporting(page, { views: [unitView] }); await page.goto("/reporting");
  await expect(page.getByRole("table", { name: "Business Units" })).toBeVisible();
  await tabTo(page, viewName(page));
  await page.keyboard.type("Mine");
  await tabTo(page, saveButton(page));
  await page.keyboard.press("Enter");
  await expect(picker(page).locator("option")).toHaveCount(3);
  expect(fixture.puts).toHaveLength(1);
  await tabTo(page, picker(page));
  await page.keyboard.press("I");
  await expect(page).toHaveURL(new RegExp(`/reporting/units/${buId}`));
  await expect(page.getByRole("table", { name: "Projects" })).toBeVisible();
  await expect(page.locator(":focus")).toHaveCount(1);
});

for (const theme of ["light", "dark"]) test(`saved views load error passes axe in ${theme} with reduced motion`, async ({ page }) => {
  await stubReporting(page, { viewsError: true }); await page.addInitScript(value => localStorage.setItem("xlr8flo.theme", value), theme);
  await page.emulateMedia({ reducedMotion: "reduce" }); await page.goto("/reporting");
  await expect(page.getByRole("button", { name: "Retry" })).toBeVisible();
  await expect(page.locator(".reporting-tables table").first()).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

for (const width of [375, 768, 1024, 1440]) test(`reporting responsive ${width}`, async ({ page }) => {
  await stubReporting(page); await page.setViewportSize({ width, height: 900 }); await page.goto("/reporting");
  await expect(page.getByRole("table", { name: "Business Units" })).toBeVisible();
  await chart(page).getByLabel("Period", { exact: true }).selectOption("range");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  if (width < 1024) {
    const heights = await page.locator(".dashboard :is(button, select, input, a, summary)").evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().height).filter(height => height > 0));
    expect(heights.filter(height => height < 43.99)).toEqual([]);
  }
  const content = await page.locator(".dashboard").evaluate(node => node.clientWidth);
  if (width === 1440) expect(content).toBeGreaterThanOrEqual(1100);
  const boxes = await page.locator(".dashboard-kpi-card").evaluateAll(nodes => nodes.map(node => { const box = node.getBoundingClientRect(); return { top: Math.round(box.top), width: box.width }; }));
  const rows = [...new Set(boxes.map(box => box.top))].map(top => boxes.filter(box => box.top === top).length);
  expect(rows).toEqual(content >= 1100 ? [5, 1] : content >= 760 ? [3, 3] : [2, 2, 1, 1]);
  if (content >= 1100 || content < 760) expect(boxes[5]!.width).toBeGreaterThan(content - 2);
});

test("loading shifts the layout by less than 0.1", async ({ page }) => {
  await stubReporting(page, { delayMs: 500 });
  await page.addInitScript(() => {
    const state = window as unknown as { shift: number };
    state.shift = 0;
    new PerformanceObserver(list => {
      for (const entry of list.getEntries()) {
        const shift = entry as PerformanceEntry & { value: number; hadRecentInput: boolean };
        if (!shift.hadRecentInput) state.shift += shift.value;
      }
    }).observe({ type: "layout-shift", buffered: true });
  });
  await page.goto("/reporting");
  await expect(page.locator(".dashboard-kpi-skeleton")).toHaveCount(6);
  await expect(page.getByRole("table", { name: "Business Units" })).toBeVisible();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  expect(await page.evaluate(() => (window as unknown as { shift: number }).shift)).toBeLessThan(0.1);
});

test("the project dashboard chart skips a child whose balance is not served", async ({ page }) => {
  await stubDashboard(page);
  const hidden = { id: reportProjectId, number: "PRJ-0009", name: "Restricted", status: "active", depth: 2, balance: null, consumption_percent: null, children: [] };
  await page.route(`**/api/v1/projects/${projectId}/tree*`, route => route.fulfill({ json: { tree: { ...hidden, id: projectId, depth: 1, children: [hidden] }, truncated: false } }));
  await page.goto(`/projects/${projectId}/dashboard`);
  await expect(page.getByText("No child project budgets to compare.")).toBeVisible();
});

const exportGroup = (page: Page) => page.getByRole("group", { name: "Export" });
const exports = (fixture: Awaited<ReturnType<typeof stubReporting>>) => fixture.requests.filter(request => request.path === "/api/v1/reporting/export");

for (const [label, format, route, kind, extra] of [
  ["PDF", "pdf", "/reporting", "organization", {}],
  ["HTML", "html", `/reporting/units/${buId}`, "unit", { unit_id: buId }],
  ["Excel", "xlsx", `/reporting/projects/${reportProjectId}`, "project", { project_id: reportProjectId }],
] as const) {
  test(`export ${label} downloads the ${kind} report with the filters shown`, async ({ page }) => {
    const fixture = await stubReporting(page);
    await page.goto(`${route}?grain=quarter&period=range&from=2026-04-01&to=2026-09-30&cursor=page-2`);
    const download = page.waitForEvent("download");
    await exportGroup(page).getByRole("button", { name: label }).click();
    const filename = `xlr8flo-${kind}-report-2026-12-07.${format}`;
    expect((await download).suggestedFilename()).toBe(filename);
    await expect(exportGroup(page).getByRole("status").filter({ hasText: "Downloaded" })).toHaveText(`Downloaded ${filename}.`);
    expect(exports(fixture)).toHaveLength(1);
    const query = Object.fromEntries(exports(fixture)[0]!.query);
    const { time_zone, decimal_mark, group_mark, ...rest } = query;
    expect(rest).toEqual({ format, grain: "quarter", period: "range", from: "2026-04-01", to: "2026-09-30", ...extra });
    expect([typeof time_zone, decimal_mark, group_mark]).toEqual(["string", ".", ","]);
  });
}

test("export error keeps the server detail and the button retries", async ({ page }) => {
  const fixture = await stubReporting(page, { exportError: true });
  let downloads = 0; page.on("download", () => { downloads += 1; });
  await page.goto("/reporting");
  const excel = exportGroup(page).getByRole("button", { name: "Excel" });
  await excel.click();
  await expect(exportGroup(page).getByRole("alert")).toHaveText(`${exportDetail} Your entries and loaded data are preserved. Correct the issue or retry.`);
  await excel.click();
  await expect.poll(() => exports(fixture).length).toBe(2);
  expect(downloads).toBe(0);
});

test("E19-S03: a throttled export says how long to wait, sync and background", async ({ page }) => {
  await stubReporting(page, { tooLarge: true });
  const refused = { status: 429, contentType: "application/problem+json", headers: { "Retry-After": "42" }, body: JSON.stringify({ status: 429, code: "TOO_MANY_REQUESTS" }) };
  const message = "Too many requests. Wait 42 seconds and try again.";
  await page.goto("/reporting?grain=quarter&period=ytd");
  await page.route("**/api/v1/reporting/exports", route => route.request().method() === "POST" ? route.fulfill(refused) : route.fallback());
  await exportGroup(page).getByRole("button", { name: "Excel" }).click();
  await exportGroup(page).getByRole("button", { name: "Run in background" }).click();
  await expect(exportGroup(page).getByText(message)).toBeVisible();
  await page.route("**/api/v1/reporting/export?**", route => route.fulfill(refused));
  await exportGroup(page).getByRole("button", { name: "PDF" }).click();
  await expect(exportGroup(page).getByRole("alert")).toContainText(message);
  await expect(page).toHaveURL(/grain=quarter&period=ytd/);
});

test("export busy: marked, never disabled, one request", async ({ page }) => {
  const fixture = await stubReporting(page, { exportDelayMs: 600 }); await page.goto("/reporting");
  const pdf = exportGroup(page).getByRole("button", { name: "PDF" });
  const download = page.waitForEvent("download");
  await pdf.click();
  await expect(pdf).toHaveAttribute("aria-busy", "true");
  await expect(exportGroup(page)).toContainText("Preparing the PDF export.");
  expect(await pdf.isDisabled()).toBe(false); // read once: a retrying assertion would wait the disabled state out
  await pdf.click();
  await download;
  expect(exports(fixture)).toHaveLength(1);
});

test("a denied page offers no export", async ({ page }) => {
  await stubReporting(page, { denyDefinitions: true }); await page.goto("/reporting");
  await expect(page.getByText("needs a reporting grant for the whole organisation")).toBeVisible();
  await expect(exportGroup(page)).toHaveCount(0);
});

test("keyboard only: export a PDF and keep focus", async ({ page }) => {
  await stubReporting(page, { exportDelayMs: 200 }); await page.goto("/reporting");
  await expect(page.getByRole("table", { name: "Business Units" })).toBeVisible();
  const pdf = exportGroup(page).getByRole("button", { name: "PDF" });
  await tabTo(page, pdf);
  const download = page.waitForEvent("download");
  await page.keyboard.press("Enter");
  await expect(pdf).toBeFocused();
  await download;
  await expect(exportGroup(page)).toContainText("Downloaded");
  await expect(pdf).toBeFocused();
  expect(await pdf.evaluate(node => node.matches(":focus-visible") && getComputedStyle(node).outlineStyle !== "none")).toBe(true);
});

for (const theme of ["light", "dark"]) for (const state of ["idle", "error", "help"] as const) {
  test(`export ${state} passes axe in ${theme}`, async ({ page }) => {
    await stubReporting(page, { exportError: state === "error" }); await page.addInitScript(value => localStorage.setItem("xlr8flo.theme", value), theme);
    await page.emulateMedia({ reducedMotion: "reduce" }); await page.goto("/reporting");
    await expect(page.locator(".reporting-tables table").first()).toBeVisible();
    if (state === "error") { await exportGroup(page).getByRole("button", { name: "PDF" }).click(); await expect(exportGroup(page).getByRole("alert")).toBeVisible(); }
    if (state === "help") { await page.getByRole("button", { name: "About Export" }).click(); await expect(page.locator(".help-bubble").getByRole("status")).toBeVisible(); }
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

// Governed shared views (E15-S16).
const sharedView = (changes: Record<string, unknown> = {}) => ({ id: "s-org", name: "Org board pack", unit_id: null, project_id: null, grain: "month", period: "fiscal_year", from_date: null, to_date: null, status: "published", version: 1, ...changes });
const unitShared = () => sharedView({ id: "s-unit", name: "Infra weekly", unit_id: buId, grain: "week", version: 3 });
const sharedPicker = (page: Page) => page.getByRole("combobox", { name: "Shared view" });
const sharedName = (page: Page) => page.getByRole("textbox", { name: "Shared view name" });
const button = (page: Page, name: string) => page.getByRole("button", { name, exact: true });
const NO_SELECTION = "Choose a shared view first. Your report is unchanged.";

async function withCsrf(page: Page, baseURL: string | undefined, options: Parameters<typeof stubReporting>[1]) {
  await page.context().addCookies([{ name: "flo_csrf", value: "test-csrf", url: baseURL! }]);
  return stubReporting(page, options);
}

test("shared views: a reader opens one and has no publisher controls", async ({ page }) => {
  const fixture = await stubReporting(page, { shared: [unitShared(), sharedView()] }); await page.goto("/reporting");
  await expect(sharedPicker(page).locator("option")).toHaveText(["Choose a shared view", "Infra weekly", "Org board pack"]);
  await expect(sharedName(page)).toHaveCount(0);
  for (const name of ["Publish view", "Update", "Retire"]) await expect(button(page, name)).toHaveCount(0);
  await sharedPicker(page).selectOption({ label: "Infra weekly" });
  await expect(page).toHaveURL(/\/reporting$/);
  await button(page, "Open").click();
  await expect(page).toHaveURL(new RegExp(`/reporting/units/${buId}\\?grain=week&period=fiscal_year$`));
  await expect(page.getByRole("table", { name: "Projects" })).toBeVisible();
  expect(fixture.requests.some(r => r.path.endsWith("/time-series") && r.query.get("unit_id") === buId && r.query.get("grain") === "week")).toBe(true);
  await page.goBack();
  await expect(page).toHaveURL(/\/reporting$/);
  expect(fixture.writes).toEqual([]);
});

test("shared views: open, update and retire with nothing selected only explain", async ({ page }) => {
  const fixture = await stubReporting(page, { shared: [sharedView()], canPublish: true }); await page.goto("/reporting");
  await expect(sharedName(page)).toBeVisible();
  for (const name of ["Open", "Update", "Retire"]) {
    await button(page, name).click();
    await expect(page.getByRole("alert")).toHaveText(NO_SELECTION);
  }
  await expect(page.getByRole("alertdialog")).toHaveCount(0);
  await expect(page).toHaveURL(/\/reporting$/);
  expect(fixture.writes).toEqual([]);
});

test("shared views: a malformed view is dropped", async ({ page }) => {
  await stubReporting(page, { shared: [sharedView(), sharedView({ id: "x", grain: "range" }), sharedView({ id: "y", unit_id: buId, project_id: reportProjectId })] });
  await page.goto("/reporting");
  await expect(sharedPicker(page).locator("option")).toHaveText(["Choose a shared view", "Org board pack"]);
});

test("shared views: publish sends the current cut", async ({ page, baseURL }) => {
  const fixture = await withCsrf(page, baseURL, { canPublish: true }); await page.goto("/reporting?cursor=page-2");
  await expect(sharedPicker(page).locator("option")).toHaveText(["No shared views yet"]);
  await chart(page).getByLabel("Grain", { exact: true }).selectOption("quarter");
  await sharedName(page).fill("Board pack");
  await button(page, "Publish view").click();
  await expect(sharedPicker(page).locator("option")).toHaveText(["Choose a shared view", "Board pack"]);
  await expect(sharedName(page)).toHaveValue("");
  await expect(page.getByText("Published “Board pack”. Everyone who can read this report now finds it under Shared view.")).toBeVisible();
  expect(fixture.sharedWrites).toEqual([{ method: "POST", path: "/api/v1/reporting/shared-views", body: { name: "Board pack", unit_id: null, project_id: null, grain: "quarter", period: "fiscal_year", from_date: null, to_date: null, tag_ids: [], no_value_ids: [] }, key: expect.stringMatching(/^[0-9a-f-]{36}$/), ifMatch: undefined, csrf: "test-csrf" }]);
});

test("shared views: a publish retry replays after 503 and not after 422", async ({ page }) => {
  const fixture = await stubReporting(page, { canPublish: true, sharedWriteStatus: 503 }); await page.goto("/reporting");
  await sharedName(page).fill("Board pack");
  await button(page, "Publish view").click();
  await expect(page.getByRole("alert")).toContainText("Server says no. Your entries and loaded data are kept.");
  await expect(sharedName(page)).toHaveValue("Board pack");
  await expect(sharedPicker(page).locator("option")).toHaveCount(1);
  await button(page, "Publish view").click();
  await expect(sharedPicker(page).locator("option")).toHaveCount(2);
  expect(fixture.sharedWrites[1]!.key).toBe(fixture.sharedWrites[0]!.key);
  fixture.sharedWriteStatus = 422;
  await sharedName(page).fill("Second");
  await button(page, "Publish view").click();
  await expect(page.getByRole("alert")).toContainText("Server says no.");
  await button(page, "Publish view").click();
  await expect(sharedPicker(page).locator("option")).toHaveCount(3);
  expect(fixture.sharedWrites[3]!.key).not.toBe(fixture.sharedWrites[2]!.key);
});

test("shared views: an empty name is a field error", async ({ page }) => {
  const fixture = await stubReporting(page, { canPublish: true }); await page.goto("/reporting");
  await button(page, "Publish view").click();
  await expect(page.getByRole("alert")).toHaveText("Name the shared view before publishing it. Your current report settings are preserved.");
  await expect(sharedName(page)).toHaveAttribute("aria-invalid", "true");
  expect(fixture.sharedWrites).toEqual([]);
});

test("shared views: update re-points the selected view, and a conflict reloads", async ({ page }) => {
  const fixture = await stubReporting(page, { shared: [unitShared()], canPublish: true });
  await page.goto(`/reporting/units/${buId}?grain=month&period=ytd`);
  await sharedPicker(page).selectOption({ label: "Infra weekly" });
  await button(page, "Update").click();
  await expect(page.getByText("Updated “Infra weekly” to this report's settings.")).toBeVisible();
  expect(fixture.sharedWrites).toEqual([expect.objectContaining({ method: "PUT", path: "/api/v1/reporting/shared-views/s-unit", ifMatch: "3", body: { name: "Infra weekly", unit_id: buId, project_id: null, grain: "month", period: "ytd", from_date: null, to_date: null, tag_ids: [], no_value_ids: [] } })]);
  const reads = fixture.sharedReads;
  fixture.sharedWriteStatus = 409;
  await button(page, "Update").click();
  await expect(page.getByRole("alert")).toContainText("Server says no.");
  await expect.poll(() => fixture.sharedReads).toBe(reads + 1);
  await expect(sharedPicker(page)).toHaveValue("s-unit");
});

test("shared views: retire asks first and keeps the key on Try Again", async ({ page }) => {
  const fixture = await stubReporting(page, { shared: [sharedView(), unitShared()], canPublish: true }); await page.goto("/reporting");
  await sharedPicker(page).selectOption({ label: "Infra weekly" });
  await button(page, "Retire").click();
  const dialog = page.getByRole("alertdialog", { name: "Retire shared view?" });
  await expect(dialog.getByRole("button", { name: "Keep view" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("alertdialog")).toHaveCount(0);
  await expect(button(page, "Retire")).toBeFocused();
  expect(fixture.sharedWrites).toEqual([]);
  fixture.sharedWriteStatus = 503;
  await button(page, "Retire").click();
  await dialog.getByRole("button", { name: "Retire view" }).click();
  const failed = page.getByRole("alertdialog", { name: "Not retired" });
  await expect(failed).toContainText("Nothing changed. Server says no.");
  await failed.getByRole("button", { name: "Try Again" }).click();
  await expect(page.getByRole("alertdialog")).toHaveCount(0);
  await expect(page.getByText("Retired “Infra weekly”.")).toBeVisible();
  await expect(sharedPicker(page).locator("option")).toHaveText(["Choose a shared view", "Org board pack"]);
  await expect(sharedPicker(page)).toHaveValue("");
  await expect(button(page, "Retire")).toBeFocused();
  expect(fixture.sharedWrites).toHaveLength(2);
  expect(fixture.sharedWrites[1]).toEqual(expect.objectContaining({ method: "POST", path: "/api/v1/reporting/shared-views/s-unit/retire", ifMatch: "3", key: fixture.sharedWrites[0]!.key }));
  expect(fixture.sharedWrites[0]!.key).toMatch(/^[0-9a-f-]{36}$/);
});

test("shared views: a failed load leaves the report, and Retry restores focus", async ({ page }) => {
  const fixture = await stubReporting(page, { shared: [sharedView()], sharedError: true }); await page.goto("/reporting");
  await expect(page.getByRole("alert")).toHaveText("Shared views could not be loaded. Your report is unaffected.");
  await expect(picker(page)).toBeVisible();
  await expect(page.locator(".dashboard-kpi")).toHaveCount(6);
  fixture.sharedError = false;
  await button(page, "Retry").click();
  await expect(sharedPicker(page).locator("option")).toHaveText(["Choose a shared view", "Org board pack"]);
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(sharedPicker(page)).toBeFocused();
});

test("shared views: keyboard only open as a reader", async ({ page }) => {
  await stubReporting(page, { shared: [unitShared()] }); await page.goto("/reporting");
  await expect(page.getByRole("table", { name: "Business Units" })).toBeVisible();
  await tabTo(page, sharedPicker(page));
  await page.keyboard.press("I");
  await expect(sharedPicker(page)).toHaveValue("s-unit");
  await tabTo(page, button(page, "Open"));
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`/reporting/units/${buId}`));
});

test("shared views: keyboard only publish and retire", async ({ page }) => {
  const fixture = await stubReporting(page, { shared: [unitShared()], canPublish: true }); await page.goto("/reporting");
  await expect(page.getByRole("table", { name: "Business Units" })).toBeVisible();
  await tabTo(page, sharedName(page));
  await page.keyboard.type("Mine");
  await page.keyboard.press("Enter");
  await expect(sharedPicker(page).locator("option")).toHaveCount(3);
  await page.reload();
  await expect(page.getByRole("table", { name: "Business Units" })).toBeVisible();
  await tabTo(page, sharedPicker(page));
  await page.keyboard.press("I");
  await expect(sharedPicker(page)).toHaveValue("s-unit");
  await tabTo(page, button(page, "Retire"));
  await page.keyboard.press("Enter");
  await expect(button(page, "Keep view")).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(button(page, "Retire view")).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Retired “Infra weekly”.")).toBeVisible();
  await expect(button(page, "Retire")).toBeFocused();
  expect(fixture.sharedWrites.map(write => write.method)).toEqual(["POST", "POST"]);
});

for (const theme of ["light", "dark"]) for (const state of ["publisher", "retire dialog", "load error"] as const) {
  test(`shared views ${state} passes axe in ${theme} with reduced motion`, async ({ page }) => {
    await stubReporting(page, state === "load error" ? { sharedError: true } : { shared: [sharedView(), unitShared()], canPublish: true });
    await page.addInitScript(value => localStorage.setItem("xlr8flo.theme", value), theme);
    await page.emulateMedia({ reducedMotion: "reduce" }); await page.goto("/reporting");
    await expect(page.locator(".reporting-tables table").first()).toBeVisible();
    if (state === "load error") await expect(button(page, "Retry")).toBeVisible();
    else await sharedPicker(page).selectOption({ label: "Infra weekly" });
    if (state === "retire dialog") {
      await button(page, "Retire").click();
      await expect(page.getByRole("alertdialog")).toBeVisible();
    }
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

for (const width of [375, 768, 1024, 1440]) test(`shared views publisher responsive ${width}`, async ({ page }) => {
  await stubReporting(page, { shared: [sharedView(), unitShared()], canPublish: true });
  await page.setViewportSize({ width, height: 900 }); await page.goto("/reporting");
  await expect(page.getByRole("table", { name: "Business Units" })).toBeVisible();
  await expect(sharedName(page)).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  if (width < 1024) {
    const heights = await page.locator(".dashboard :is(button, select, input)").evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().height).filter(height => height > 0));
    expect(heights.filter(height => height < 43.99)).toEqual([]);
  }
});

test("shared views: the publisher controls arrive without shifting the layout", async ({ page }) => {
  await stubReporting(page, { shared: [sharedView(), unitShared()], canPublish: true, delayMs: 500 });
  // The list lands after the rest of the page has painted, so anything it inserts is a visible shift.
  await page.route("**/api/v1/reporting/shared-views", async route => { await new Promise(resolve => setTimeout(resolve, 2500)); await route.fallback(); });
  await page.addInitScript(() => {
    const state = window as unknown as { shift: number };
    state.shift = 0;
    new PerformanceObserver(list => {
      for (const entry of list.getEntries()) {
        const shift = entry as PerformanceEntry & { value: number; hadRecentInput: boolean };
        if (!shift.hadRecentInput) state.shift += shift.value;
      }
    }).observe({ type: "layout-shift", buffered: true });
  });
  await page.goto("/reporting");
  // Mounted before its GET settles. A late insert of one toolbar row scores under 0.1, so CLS alone would not catch it.
  await expect(sharedPicker(page).locator("option")).toHaveText(["Loading shared views…"], { timeout: 2000 });
  await expect(page.getByRole("table", { name: "Business Units" })).toBeVisible();
  await expect(sharedName(page)).toBeVisible();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  expect(await page.evaluate(() => (window as unknown as { shift: number }).shift)).toBeLessThan(0.1);
});
const progress = { current: 1, total: 3, message: "Reading figures" };
const exportsTable = (page: Page) => page.getByRole("table", { name: "Your exports" });
const everyStatus = () => [
  exportRow(1, "queued"), exportRow(2, "running", { progress }), exportRow(3, "done"),
  exportRow(4, "failed", { error: "The export could not be built. Try again." }), exportRow(5, "cancelled"), exportRow(6, "expired"),
];

test("a report too large to download is queued once, with the page's parameters", async ({ page }) => {
  const fixture = await stubReporting(page, { tooLarge: true }); await page.goto("/reporting?grain=quarter&period=ytd");
  await exportGroup(page).getByRole("button", { name: "Excel" }).click();
  await expect(exportGroup(page).getByRole("alert")).toContainText("This report is too large to download now. Run it in the background and we will notify you when it is ready.");
  await exportGroup(page).getByRole("button", { name: "Run in background" }).click();
  await expect(exportGroup(page).getByRole("status").filter({ hasText: "Export queued. It starts within 15 minutes." })).toBeFocused();
  expect(fixture.posts).toHaveLength(1);
  expect(fixture.posts[0]!.body).toEqual(Object.fromEntries(exports(fixture)[0]!.query));
  expect(fixture.posts[0]!.key).toMatch(/^[0-9a-f-]{36}$/);
  await exportGroup(page).getByRole("link", { name: "View your exports" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Your exports" })).toBeVisible();
});

test("a refused background export says why and the button stays usable", async ({ page }) => {
  await stubReporting(page, { tooLarge: true, queueError: true, exportDelayMs: 600 }); await page.goto("/reporting");
  await exportGroup(page).getByRole("button", { name: "PDF" }).click();
  const run = exportGroup(page).getByRole("button", { name: "Run in background" });
  await run.click();
  expect(await run.isDisabled()).toBe(false); // in flight: buttons here are never disabled
  await expect(exportGroup(page).getByText(tooManyDetail, { exact: true })).toBeVisible();
  await expect(run).toBeEnabled();
});

test("your exports shows every status in words with an icon, and downloads a ready one", async ({ page }) => {
  await stubReporting(page, { exports: everyStatus() }); await page.goto("/reporting/exports");
  const rows = exportsTable(page).locator("tbody tr");
  await expect(rows).toHaveCount(6);
  for (const [i, text] of ["Queued", "Running", "Ready", "Failed", "Cancelled", "Expired after 7 days"].entries()) {
    await expect(rows.nth(i).locator("td").nth(2)).toContainText(text);
    await expect(rows.nth(i).locator("td").nth(2).locator("svg")).toHaveCount(1);
  }
  await expect(rows.nth(1)).toContainText("Reading figures, 1 of 3");
  await expect(rows.nth(3)).toContainText("The export could not be built. Try again.");
  const download = page.waitForEvent("download");
  await rows.nth(2).getByRole("button", { name: /^Download/ }).click();
  expect((await download).suggestedFilename()).toBe("stored.xlsx");
});

test("cancelling a running export shows Cancelling", async ({ page }) => {
  const fixture = await stubReporting(page, { exports: [exportRow(2, "running", { progress })] }); await page.goto("/reporting/exports");
  await page.getByRole("button", { name: /^Cancel/ }).click();
  await expect(exportsTable(page)).toContainText("Cancelling…");
  expect(fixture.posts.map(post => post.path)).toEqual([`/api/v1/reporting/exports/${exportRow(2, "running").id}/cancel`]);
});

test("keyboard only: cancel an export and keep focus on its action cell", async ({ page }) => {
  await stubReporting(page, { exports: [exportRow(1, "queued")] }); await page.goto("/reporting/exports");
  const cancel = page.getByRole("button", { name: /^Cancel/ });
  await expect(cancel).toBeVisible();
  for (let i = 0; i < 60 && !(await cancel.evaluate(node => node === document.activeElement)); i++) await page.keyboard.press("Tab");
  await expect(cancel).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(exportsTable(page)).toContainText("Cancelled");
  await expect(exportsTable(page).locator("tbody td").last()).toBeFocused();
});

test("your exports polls each minute while one is open, then stops", async ({ page }) => {
  await page.clock.install();
  const fixture = await stubReporting(page, { exports: [exportRow(2, "running", { progress })] }); await page.goto("/reporting/exports");
  const lists = () => fixture.requests.filter(request => request.path === "/api/v1/reporting/exports").length;
  await expect(exportsTable(page)).toContainText("Running");
  const first = lists();
  fixture.exports = [exportRow(2, "done")];
  await page.clock.runFor(61_000);
  await expect(exportsTable(page)).toContainText("Ready");
  expect(lists()).toBe(first + 1);
  await page.clock.runFor(180_000);
  expect(lists()).toBe(first + 1);
});

test("your exports has an empty state and an error state with Retry", async ({ page }) => {
  const fixture = await stubReporting(page, { exportsError: true }); await page.goto("/reporting/exports");
  await expect(page.getByRole("alert")).toContainText("The service is unavailable.");
  fixture.exportsError = false;
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByText("No exports yet. Large reports you run in the background appear here.")).toBeVisible();
});

for (const theme of ["light", "dark"]) {
  test(`your exports with rows passes axe in ${theme}`, async ({ page }) => {
    await stubReporting(page, { exports: everyStatus() }); await page.addInitScript(value => localStorage.setItem("xlr8flo.theme", value), theme);
    await page.goto("/reporting/exports");
    await expect(exportsTable(page)).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { buId, dimensions, fundingId, grantId, highId, loanId, lowId, notReportableDetail, oldId, reportProjectId, riskId, stubReporting, unknownId, type Logged } from "./reporting-fixture";

const facet = (page: Page) => page.locator(".reporting-filters");
const summary = (page: Page) => facet(page).locator("summary");
const group = (page: Page, name: string) => facet(page).getByRole("group", { name });
const box = (page: Page, name: string, label: string) => group(page, name).getByLabel(label, { exact: true });
const apply = (page: Page) => page.getByRole("button", { name: "Apply filters" });
const clear = (page: Page) => page.getByRole("button", { name: "Clear filters" });
const breakdown = (page: Page) => page.locator(".reporting-breakdown");
const breakBy = (page: Page) => page.getByRole("combobox", { name: "Break down by" });
const filtered = `tag=${grantId}&tag=${loanId}&no_value=${riskId}`;
const sent = (request: Logged) => [request.query.getAll("tag"), request.query.getAll("no_value")];
const expected = [[grantId, loanId], [riskId]];

async function open(page: Page, url = "/reporting") {
  await page.goto(url);
  await summary(page).click();
}

/** Every panel's data request; definitions, dimensions and the shared list take no filter. */
const panelRequests = (requests: Logged[]) => requests.filter(r => /\/(values|mine|time-series|drill|drill\/units\/[^/]+|breakdown)$/.test(r.path));

test("apply: exact URL, every panel request carries the filter, Back clears it", async ({ page }) => {
  const fixture = await stubReporting(page, { dimensions });
  await open(page, "/reporting?cursor=page-2");
  await box(page, "Funding Source", "Loan").check();
  await box(page, "Funding Source", "Grant").check();
  await box(page, "Risk Tier", "(No value)").check();
  fixture.requests.length = 0;
  await apply(page).click();
  await expect(page).toHaveURL(`/reporting?grain=month&period=fiscal_year&${filtered}`);
  await expect(summary(page)).toHaveText("Filters (3 applied)");
  await expect(facet(page).getByText("Showing top-level projects, with all their sub-projects, that have: Funding Source: Grant, Loan; Risk Tier: (No value).")).toBeVisible();
  await expect.poll(() => panelRequests(fixture.requests).length).toBe(9);
  expect(panelRequests(fixture.requests).filter(r => r.path.endsWith("/values"))).toHaveLength(6);
  expect(fixture.requests.filter(r => r.path.endsWith("/time-series")).map(r => r.query.get("grain")).sort()).toEqual(["month", "range"]);
  for (const request of panelRequests(fixture.requests)) expect(sent(request), request.path).toEqual(expected);
  fixture.requests.length = 0;
  await page.goBack();
  await expect(summary(page)).toHaveText("Filters");
  await expect(box(page, "Funding Source", "Grant")).not.toBeChecked();
  await expect.poll(() => panelRequests(fixture.requests).length).toBe(9);
  for (const request of panelRequests(fixture.requests)) expect(request.query.has("tag")).toBe(false);
});

for (const [name, url, paths] of [
  ["unit", `/reporting/units/${buId}`, [`/drill/units/${buId}`, "/time-series", "/values"]],
  ["your projects", "/reporting/mine", ["/mine", "/time-series/mine"]],
] as const) {
  test(`${name} carries the filter`, async ({ page }) => {
    const fixture = await stubReporting(page, { dimensions });
    await page.goto(`${url}?${filtered}`);
    for (const path of paths) await expect.poll(() => fixture.requests.some(r => r.path.endsWith(path))).toBe(true);
    for (const request of panelRequests(fixture.requests)) expect(sent(request), request.path).toEqual(expected);
  });
}

test("a project page has no facet, no breakdown and sends no filter", async ({ page }) => {
  const fixture = await stubReporting(page, { dimensions });
  await page.goto(`/reporting/projects/${reportProjectId}?tag=${grantId}&by=${fundingId}`);
  await expect(page.getByRole("table", { name: "Sub-Projects" })).toBeVisible();
  await expect(facet(page)).toHaveCount(0);
  await expect(breakBy(page)).toHaveCount(0);
  expect(fixture.requests.filter(r => r.query.has("tag") || r.path.includes("breakdown") || r.path.endsWith("dimensions"))).toEqual([]);
});

test("breakdown: rows as served, overlap said only when true, never a total", async ({ page }) => {
  const fixture = await stubReporting(page, { dimensions });
  await page.goto(`/reporting?${filtered}`);
  await expect(breakBy(page)).toBeVisible();
  expect(fixture.requests.filter(r => r.path.includes("breakdown"))).toEqual([]);
  await breakBy(page).selectOption({ label: "Funding Source" });
  await expect(page).toHaveURL(new RegExp(`by=${fundingId}`));
  const table = page.getByRole("table", { name: "By Funding Source" });
  await expect(table.locator("tbody th")).toHaveText(["Grant", "Loan", "Old (retired)", "(No value)"]);
  await expect(table.locator("tbody th .tag")).toHaveCount(3);
  await expect(table.locator("tbody th .tag").first()).toHaveAttribute("data-swatch", "teal");
  await page.locator("html").evaluate(root => { root.style.filter = "saturate(0)"; });
  await expect(table.locator("tbody th")).toHaveText(["Grant", "Loan", "Old (retired)", "(No value)"]);
  const request = fixture.requests.find(r => r.path.endsWith("/breakdown"))!;
  expect(request.query.get("group_id")).toBe(fundingId);
  expect(sent(request)).toEqual(expected);
  const overlap = breakdown(page).getByText("rows may overlap");
  await expect(overlap).toBeVisible();
  await expect(breakdown(page).locator("table tfoot")).toHaveCount(0);
  await expect(breakdown(page).locator("th, td").filter({ hasText: /^Total$/ })).toHaveCount(0);
  await breakBy(page).selectOption({ label: "Risk Tier" });
  await expect(page.getByRole("table", { name: "By Risk Tier" })).toBeVisible();
  await expect(overlap).toHaveCount(0);

  await page.goto(`/reporting/units/${buId}?by=${riskId}`);
  await expect(page.getByRole("table", { name: "By Risk Tier" })).toBeVisible();
  expect(fixture.requests.filter(r => r.path.endsWith("/breakdown")).at(-1)!.query.get("unit_id")).toBe(buId);
  await page.goto(`/reporting/mine?by=${riskId}`);
  await expect(page.getByRole("table", { name: "By Risk Tier" })).toBeVisible();
  expect(fixture.requests.some(r => r.path.endsWith("/breakdown/mine"))).toBe(true);
});

test("a draft with tags and (No value) in one group, or 11 tags, is refused and kept", async ({ page }) => {
  await stubReporting(page, { dimensions });
  await open(page);
  await box(page, "Funding Source", "Grant").check();
  await box(page, "Funding Source", "(No value)").check();
  await apply(page).click();
  const errors = facet(page).getByRole("alert");
  await expect(errors).toBeFocused();
  await expect(errors).toContainText("Choose tags or (No value) in Funding Source, not both.");
  await expect(box(page, "Funding Source", "Grant")).toBeChecked();
  await expect(box(page, "Funding Source", "(No value)")).toBeChecked();
  await expect(page).toHaveURL(/\/reporting$/);

  const many = [{ ...dimensions[0]!, tags: Array.from({ length: 11 }, (_, i) => ({ id: `cccccccc-0000-4000-8000-0000000000${10 + i}`, name: `T${i}`, retired: false, swatch: "teal" as const })) }];
  await stubReporting(page, { dimensions: many });
  await open(page);
  for (let i = 0; i < 11; i++) await box(page, "Funding Source", `T${i}`).check();
  await apply(page).click();
  await expect(errors).toBeFocused();
  await expect(errors).toContainText("Choose at most 10 tags and 5 (No value) groups.");
  await expect(box(page, "Funding Source", "T10")).toBeChecked();
  await expect(page).toHaveURL(/\/reporting$/);
});

test("a retired tag is offered only while selected", async ({ page }) => {
  await stubReporting(page, { dimensions });
  await open(page);
  await expect(box(page, "Funding Source", "Grant")).toBeVisible();
  await expect(group(page, "Funding Source").getByText("Old")).toHaveCount(0);
  await open(page, `/reporting?tag=${oldId}`);
  await box(page, "Funding Source", "Old (retired)").uncheck();
  await apply(page).click();
  await expect(page).toHaveURL(/\/reporting\?grain=month&period=fiscal_year$/);
});

test("an unavailable filter is explained and can be removed", async ({ page }) => {
  await stubReporting(page, { dimensions, notReportable: true });
  await open(page, `/reporting?tag=${unknownId}&no_value=${riskId}`);
  await expect(page.getByRole("alert").filter({ hasText: notReportableDetail }).first()).toBeVisible();
  await expect(facet(page).getByText("1 filter(s) in this address are not available to you")).toBeVisible();
  await page.getByRole("button", { name: "Remove unavailable filters" }).click();
  await expect(page).toHaveURL(`/reporting?grain=month&period=fiscal_year&no_value=${riskId}`);
  await expect(summary(page)).toBeFocused();
});

test("saved views keep the filter, and the home card asks with it", async ({ page }) => {
  const fixture = await stubReporting(page, { dimensions });
  await page.goto(`/reporting?${filtered}`);
  await page.getByRole("textbox", { name: "View name" }).fill("Grants");
  await page.getByRole("button", { name: "Save view", exact: true }).click();
  await expect.poll(() => fixture.puts.length).toBe(1);
  expect(fixture.puts[0]!.views).toEqual([expect.objectContaining({ tags: [grantId, loanId], noValue: [riskId] })]);
  const view = fixture.puts[0]!.views[0] as { id: string };
  await page.goto("/reporting");
  await page.getByRole("combobox", { name: "Saved view" }).selectOption({ label: "Grants" });
  await expect(page).toHaveURL(`/reporting?grain=month&period=fiscal_year&${filtered}`);
  fixture.home = [{ id: "card-1", name: "Grants", card: "view", viewId: view.id }];
  fixture.requests.length = 0;
  await page.goto("/");
  await expect.poll(() => fixture.requests.filter(r => r.path.endsWith("/time-series")).length).toBe(2);
  for (const request of fixture.requests.filter(r => r.path.endsWith("/time-series"))) expect(sent(request)).toEqual(expected);
});

test("shared views publish, open and never filter a project", async ({ page }) => {
  const served = { id: "s-1", name: "Grant pack", unit_id: null, project_id: null, grain: "month", period: "fiscal_year", from_date: null, to_date: null, tag_ids: [grantId], no_value_ids: [], status: "published", version: 1 };
  const fixture = await stubReporting(page, { dimensions, canPublish: true, shared: [served] });
  const publish = async (url: string, name: string) => {
    await page.goto(url);
    await page.getByRole("textbox", { name: "Shared view name" }).fill(name);
    const count = fixture.sharedWrites.length;
    await page.getByRole("button", { name: "Publish view", exact: true }).click();
    await expect.poll(() => fixture.sharedWrites.length).toBe(count + 1);
    return fixture.sharedWrites.at(-1)!.body;
  };
  expect(await publish(`/reporting?${filtered}`, "A")).toMatchObject({ tag_ids: [grantId, loanId], no_value_ids: [riskId] });
  expect(await publish(`/reporting/projects/${reportProjectId}?tag=${grantId}`, "B")).toMatchObject({ tag_ids: [], no_value_ids: [] });
  await page.goto("/reporting");
  await page.getByRole("combobox", { name: "Shared view" }).selectOption({ label: "Grant pack" });
  await page.getByRole("button", { name: "Open", exact: true }).click();
  await expect(page).toHaveURL(`/reporting?grain=month&period=fiscal_year&tag=${grantId}`);
});

test("a filtered export carries the filter and never runs in the background", async ({ page }) => {
  const fixture = await stubReporting(page, { dimensions, tooLarge: true });
  await page.goto(`/reporting?${filtered}`);
  await page.getByRole("group", { name: "Export" }).getByRole("button", { name: "PDF" }).click();
  await expect(page.getByText("Background exports do not carry label filters")).toBeVisible();
  expect(sent(fixture.requests.find(r => r.path === "/api/v1/reporting/export")!)).toEqual(expected);
  await expect(page.getByRole("button", { name: "Run in background" })).toHaveCount(0);
  expect(fixture.posts).toEqual([]);
});

async function tabTo(page: Page, target: ReturnType<Page["locator"]>) {
  for (let i = 0; i < 80; i++) {
    if (await target.evaluate(node => node === document.activeElement)) return;
    await page.keyboard.press("Tab");
  }
  await expect(target).toBeFocused();
}

test("keyboard only: open, tick, apply, clear and break down", async ({ page }) => {
  await stubReporting(page, { dimensions });
  await page.goto("/reporting");
  await expect(page.getByRole("table", { name: "Business Units" })).toBeVisible();
  await tabTo(page, summary(page));
  await page.keyboard.press("Enter");
  await tabTo(page, box(page, "Funding Source", "Grant"));
  await page.keyboard.press("Space");
  await tabTo(page, apply(page));
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`tag=${grantId}`));
  await expect(apply(page)).toBeFocused();
  await tabTo(page, clear(page));
  await page.keyboard.press("Enter");
  await expect(page).not.toHaveURL(/tag=/);
  await expect(clear(page)).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(facet(page).getByText("No filters are applied.")).toBeVisible();
  await expect(clear(page)).toBeFocused();
  await tabTo(page, breakBy(page));
  // Type-ahead, as the grain select test does: macOS opens a popup on the arrow keys.
  await page.keyboard.press("f");
  await expect(page.getByRole("table", { name: "By Funding Source" })).toBeVisible();
  await expect(breakBy(page)).toBeFocused();
});

for (const theme of ["light", "dark"]) for (const state of ["selection", "errors", "breakdown", "unavailable"] as const) {
  test(`${state} passes axe in ${theme} with reduced motion`, async ({ page }) => {
    await stubReporting(page, { dimensions, notReportable: state === "unavailable" });
    await page.addInitScript(value => localStorage.setItem("xlr8flo.theme", value), theme);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await open(page, state === "unavailable" ? `/reporting?tag=${unknownId}` : state === "breakdown" ? `/reporting?by=${fundingId}` : "/reporting");
    if (state === "selection") await box(page, "Risk Tier", "High").check();
    if (state === "errors") { await box(page, "Risk Tier", "Low").check(); await box(page, "Risk Tier", "(No value)").check(); await apply(page).click(); await expect(facet(page).getByRole("alert")).toBeVisible(); }
    if (state === "breakdown") await expect(page.getByRole("table", { name: "By Funding Source" })).toBeVisible();
    if (state === "unavailable") await expect(page.getByRole("button", { name: "Remove unavailable filters" })).toBeVisible();
    else await expect(page.getByRole("table", { name: "Business Units" })).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

for (const width of [375, 768, 1024, 1440]) {
  test(`facet and breakdown fit ${width}px`, async ({ page }) => {
    await stubReporting(page, { dimensions });
    await page.setViewportSize({ width, height: 900 });
    await open(page, `/reporting?tag=${highId}&tag=${lowId}&by=${fundingId}`);
    await expect(page.getByRole("table", { name: "By Funding Source" })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    if (width < 1024) for (const target of [...await facet(page).locator("label").all(), ...await facet(page).locator("form button").all(), summary(page)])
      expect((await target.boundingBox())!.height).toBeGreaterThanOrEqual(43.99);
  });
}

test("late dimensions shift the layout by less than 0.1", async ({ page }) => {
  await stubReporting(page, { dimensions, dimensionsDelayMs: 600 });
  await page.addInitScript(() => {
    const store = window as unknown as { cls: number };
    store.cls = 0;
    new PerformanceObserver(list => {
      for (const entry of list.getEntries() as unknown as { value: number; hadRecentInput: boolean }[]) if (!entry.hadRecentInput) store.cls += entry.value;
    }).observe({ type: "layout-shift", buffered: true });
  });
  await page.goto("/reporting");
  await expect(summary(page)).toBeVisible();
  await expect(breakBy(page)).toBeVisible();
  expect(await page.evaluate(() => (window as unknown as { cls: number }).cls)).toBeLessThan(0.1);
});

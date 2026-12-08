import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { buId, stubReporting } from "./reporting-fixture";

const homePath = "PUT /api/v1/me/grid-preferences/dashboard.home";
const mine = { id: "m", name: "Your projects", card: "figures", scope: { kind: "mine" } };
const org = { id: "o", name: "Organisation", card: "figures", scope: { kind: "organization" } };
const unit = { id: "u", name: "INFRA Infrastructure", card: "figures", scope: { kind: "unit", id: buId } };
const orgView = { id: "org-view", name: "Org by year", target: { kind: "organization" }, grain: "year", period: "ytd" };
const unitView = { id: "unit-view", name: "Infra weekly", target: { kind: "unit", id: buId }, grain: "week", period: "fiscal_year" };
const viewCard = (id: string, name: string, viewId: string) => ({ id, name, card: "view", viewId });

const section = (page: Page, name: string) => page.locator("section").filter({ has: page.getByRole("heading", { level: 2, name, exact: true, includeHidden: true }) }).last();
const button = (page: Page, name: string) => page.getByRole("button", { name, exact: true });
const headings = (page: Page) => page.locator("main h2:visible");
const rows = (page: Page) => page.locator(".home-cards li > span");
const choose = async (page: Page, label: string) => { await page.getByLabel("Card", { exact: true }).selectOption({ label }); await button(page, "Add").click(); };

test.beforeEach(async ({ page, baseURL }) => { await page.context().addCookies([{ name: "flo_csrf", value: "test-csrf", url: baseURL! }]); });

test("default home: one Your projects card read from the mine routes only", async ({ page }) => {
  const fixture = await stubReporting(page); await page.goto("/");
  await expect(page.getByRole("region", { name: "Your projects", exact: true }).locator(".dashboard-kpi")).toHaveCount(6);
  await expect(headings(page)).toHaveText(["Your projects"]);
  await expect(page.getByRole("link", { name: "Open report" })).toHaveAttribute("href", "/reporting/mine");
  expect(fixture.requests.filter(r => r.path.endsWith("/mine"))).toHaveLength(6);
  expect(fixture.requests.filter(r => r.path === "/api/v1/reporting/kpis/").map(r => r.query.get("audience"))).toEqual(["operational"]);
  expect(fixture.requests.filter(r => r.path.endsWith("/values") || r.path.includes("/time-series"))).toEqual([]);
});

test("customise round-trip: add, reorder, one PUT, and the order survives a reload", async ({ page }) => {
  const fixture = await stubReporting(page, { views: [orgView] }); await page.goto("/");
  await button(page, "Customise").click();
  await choose(page, "Key figures, organisation");
  await choose(page, "Org by year");
  await expect(page.getByLabel("Card", { exact: true }).locator("option")).toHaveCount(2);
  await button(page, "Move Org by year up").click();
  await button(page, "Move Org by year up").click();
  await expect(rows(page)).toHaveText(["Org by year", "Your projects", "Organisation"]);
  await button(page, "Save").click();
  await expect(page.getByText("Home dashboard saved.")).toBeVisible();
  await expect(button(page, "Customise")).toBeFocused();
  expect(fixture.writes).toEqual([homePath]);
  expect((fixture.homePuts[0] as { id: string }[]).map(({ id: _, ...card }) => card)).toEqual([
    { name: "Org by year", card: "view", viewId: "org-view" },
    { name: "Your projects", card: "figures", scope: { kind: "mine" } },
    { name: "Organisation", card: "figures", scope: { kind: "organization" } },
  ]);
  await page.reload();
  await expect(page.getByRole("figure", { name: "Org by year" }).locator("tbody tr").first()).toBeVisible();
  await expect(headings(page)).toHaveText(["Org by year", "Your projects", "Organisation"]);
  await expect(page.getByRole("link", { name: "Open report" }).first()).toHaveAttribute("href", "/reporting?grain=year&period=ytd");
});

test("limit and duplicate: neither adds a card or writes", async ({ page }) => {
  const eight = Array.from({ length: 8 }, (_, i) => viewCard(`c${i}`, `Card ${i}`, `gone-${i}`));
  const fixture = await stubReporting(page, { home: eight }); await page.goto("/");
  await button(page, "Customise").click();
  await choose(page, "Key figures, organisation");
  await expect(page.getByText("A home dashboard holds up to 8 cards. Remove one to add another.")).toBeVisible();
  await expect(rows(page)).toHaveCount(8);
  await button(page, "Save").click();
  await expect(button(page, "Customise")).toBeFocused();
  expect(fixture.writes).toEqual([]);
  await button(page, "Customise").click();
  await button(page, "Remove Card 7").click();
  await choose(page, "Key figures, organisation");
  await button(page, "Remove Card 6").click();
  await choose(page, "Key figures, organisation");
  await expect(page.getByText("That card is already on your home dashboard.")).toBeVisible();
  await expect(rows(page)).toHaveCount(7);
  await button(page, "Cancel").click();
  expect(fixture.writes).toEqual([]);
});

test("Save after a refused duplicate sends nothing", async ({ page }) => {
  const fixture = await stubReporting(page); await page.goto("/");
  await button(page, "Customise").click();
  await choose(page, "Key figures, your projects");
  await expect(page.getByText("That card is already on your home dashboard.")).toBeVisible();
  await button(page, "Save").click();
  await expect(button(page, "Customise")).toBeFocused();
  expect(fixture.writes).toEqual([]);
});

test("absent, never zero: a refused organisation card is hidden and named in Customise", async ({ page }) => {
  await stubReporting(page, { home: [org, mine], denyValues: true }); await page.goto("/");
  await expect(section(page, "Your projects").locator(".dashboard-kpi")).toHaveCount(6);
  const refused = section(page, "Organisation");
  await expect(refused).toBeHidden();
  await expect(refused.locator(".dashboard-kpi")).toHaveCount(0);
  await button(page, "Customise").click();
  await expect(rows(page)).toHaveText(["Organisation (not available to you)", "Your projects"]);
  await expect(section(page, "Your projects")).toBeHidden();
  await expect(button(page, "Remove Organisation")).toBeVisible();
});

test("inaccessible and deleted saved views are not drawn, and Customise says why", async ({ page }) => {
  await stubReporting(page, { unitError: 404, views: [unitView], home: [viewCard("a", "Infra weekly", "unit-view"), viewCard("b", "Old cut", "gone")] });
  await page.goto("/");
  await expect(page.getByText("Nothing to show here yet. Choose Customise to add key figures or a saved report.")).toBeVisible();
  await expect(headings(page)).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Open report" })).toHaveCount(0);
  await button(page, "Customise").click();
  await expect(rows(page)).toHaveText(["Infra weekly (not available to you)", "Old cut (saved report deleted)"]);
});

test("a malformed card is dropped and the rest are kept", async ({ page }) => {
  await stubReporting(page, { home: [{ id: "x", name: "Crafted", card: "figures", scope: { kind: "unit", id: "../x" }, href: "/administration" }, mine] });
  await page.goto("/");
  await expect(headings(page)).toHaveText(["Your projects"]);
  await expect(page.getByText("Crafted")).toHaveCount(0);
});

test("a stored empty list stays empty", async ({ page }) => {
  await stubReporting(page, { home: [] }); await page.goto("/");
  await expect(page.getByText("Nothing to show here yet.")).toBeVisible();
  await expect(page.locator(".dashboard-kpi")).toHaveCount(0);
  await expect(button(page, "Customise")).toBeVisible();
});

test("save failure keeps the edits and offers Retry", async ({ page }) => {
  const fixture = await stubReporting(page, { homePutError: true }); await page.goto("/");
  await button(page, "Customise").click();
  await choose(page, "Key figures, organisation");
  await button(page, "Save").click();
  await expect(page.getByRole("alert")).toContainText("Saving your home dashboard failed. Your changes are still here.");
  await expect(rows(page)).toHaveText(["Your projects", "Organisation"]);
  fixture.homePutError = false;
  await button(page, "Retry").click();
  await expect(page.getByText("Home dashboard saved.")).toBeVisible();
  expect(fixture.homePuts).toHaveLength(2);
});

for (const [name, home] of [["a figures card", undefined], ["no figures card", [] as unknown[]]] as const) {
  test(`no reporting role (${name}): the sentence, no Customise, no skeleton`, async ({ page }) => {
    await stubReporting(page, { denyDefinitions: true, home: home as unknown[] | undefined }); await page.goto("/");
    await expect(page.getByText("Your role does not include reporting. Use the menu or press Command K or Control K to move to your work.")).toBeVisible();
    await expect(button(page, "Customise")).toHaveCount(0);
    await expect(page.locator(".dashboard-kpi-skeleton")).toHaveCount(0);
  });
}

test("add to home from the unit page, once", async ({ page }) => {
  const fixture = await stubReporting(page); await page.goto(`/reporting/units/${buId}`);
  await button(page, "Add to home").click();
  await expect(page.getByText("Added to your home dashboard.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Go to Home" })).toHaveAttribute("href", "/");
  expect((fixture.homePuts[0] as { name: string; scope: unknown }[]).map(card => [card.name, card.scope])).toEqual([["Your projects", { kind: "mine" }], ["INFRA Infrastructure", { kind: "unit", id: buId }]]);
  await button(page, "Add to home").click();
  await expect(page.getByText("Already on your home dashboard.")).toBeVisible();
  expect(fixture.homePuts).toHaveLength(1);
});

test("add to home refuses a full dashboard and reports a failed save", async ({ page }) => {
  const fixture = await stubReporting(page, { home: Array.from({ length: 8 }, (_, i) => viewCard(`c${i}`, `Card ${i}`, `v${i}`)) });
  await page.goto(`/reporting/units/${buId}`);
  await button(page, "Add to home").click();
  await expect(page.getByText("Your home dashboard is full (8 cards).")).toBeVisible();
  expect(fixture.homePuts).toEqual([]);
  fixture.home = []; fixture.homePutError = true;
  await button(page, "Add to home").click();
  await expect(page.getByText("Adding to your home dashboard failed. Try again.")).toBeVisible();
});

test("/reporting/mine reads the mine routes, has no export or unit tables, and says what it covers", async ({ page }) => {
  const fixture = await stubReporting(page); await page.goto("/reporting/mine");
  await expect(page.getByRole("region", { name: "Key figures, your projects" }).locator(".dashboard-kpi")).toHaveCount(6);
  await expect(page.getByRole("figure", { name: "Movement over time, your projects" }).locator("tbody tr")).toHaveCount(12);
  await expect(page.getByText("Figures cover only the projects you can read.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Open the projects you can read" })).toHaveAttribute("href", "/projects");
  await expect(page.locator(".reporting-tables")).toHaveCount(0);
  await expect(page.getByRole("group", { name: /Export/ })).toHaveCount(0);
  await expect(page.locator(".dashboard-export")).toHaveCount(0);
  await page.getByText("About these figures").click();
  await expect(page.locator(".reporting-about section").first()).toContainText("Life to date");
  expect(fixture.requests.every(r => r.path === "/api/v1/reporting/kpis/" || r.path === "/api/v1/reporting/dimensions" || r.path.endsWith("/mine"))).toBe(true);
});

test("a view saved on /reporting/mine points back there", async ({ page }) => {
  const fixture = await stubReporting(page); await page.goto("/reporting/mine?grain=quarter&period=ytd");
  await page.getByRole("textbox", { name: "View name" }).fill("My quarters");
  await button(page, "Save view").click();
  await expect.poll(() => fixture.puts.length).toBe(1);
  expect(fixture.puts[0]!.views).toMatchObject([{ name: "My quarters", target: { kind: "mine" }, grain: "quarter", period: "ytd" }]);
  await page.goto("/reporting/mine");
  await page.getByRole("combobox", { name: "Saved view" }).selectOption({ label: "My quarters" });
  await expect(page).toHaveURL(/\/reporting\/mine\?grain=quarter&period=ytd$/);
});

test("keyboard only: customise, move a card, save", async ({ page }) => {
  const fixture = await stubReporting(page, { home: [mine, org, unit] }); await page.goto("/");
  await expect(button(page, "Customise")).toBeVisible();
  const tabTo = async (name: string) => {
    for (let i = 0; i < 60; i++) {
      if (await button(page, name).evaluate(node => document.activeElement === node).catch(() => false)) return;
      await page.keyboard.press("Tab");
    }
    throw new Error(`Never reached ${name}`);
  };
  await tabTo("Customise");
  await page.keyboard.press("Enter");
  await expect(button(page, "Move Your projects up")).toHaveCount(0);
  await expect(button(page, "Move INFRA Infrastructure down")).toHaveCount(0);
  await tabTo("Move Your projects down");
  await page.keyboard.press("Enter");
  await expect(rows(page)).toHaveText(["Organisation", "Your projects", "INFRA Infrastructure"]);
  await expect(button(page, "Move Your projects down")).toBeFocused();
  await page.keyboard.press("Enter");
  // Last now: the down control is gone, so focus takes the remaining move control.
  await expect(button(page, "Move Your projects up")).toBeFocused();
  await tabTo("Remove Your projects");
  await page.keyboard.press("Enter");
  await expect(button(page, "Move INFRA Infrastructure up")).toBeFocused();
  await tabTo("Save");
  await page.keyboard.press("Enter");
  await expect(page.getByText("Home dashboard saved.")).toBeVisible();
  expect((fixture.homePuts[0] as { name: string }[]).map(card => card.name)).toEqual(["Organisation", "INFRA Infrastructure"]);
});

test("a later card stays hidden until the one before it has settled", async ({ page }) => {
  await stubReporting(page, { home: [mine, org], delayMs: 1500 });
  await page.route("**/api/v1/reporting/kpis/*/mine?*", async route => { await new Promise(resolve => setTimeout(resolve, 3000)); await route.fallback(); });
  await page.goto("/");
  await expect(section(page, "Your projects").locator(".dashboard-kpi-skeleton").first()).toBeVisible();
  // The organisation card has its figures already, and still waits.
  await expect(section(page, "Organisation").locator(".dashboard-kpi")).toHaveCount(6);
  await expect(section(page, "Organisation")).toBeHidden();
  await expect(section(page, "Organisation")).toBeVisible();
});

for (const theme of ["light", "dark"]) {
  test(`home and Your projects pass axe in ${theme}`, async ({ page }) => {
    await stubReporting(page, { home: [mine, org, viewCard("v", "Org by year", "org-view"), viewCard("w", "Infra weekly", "unit-view")], views: [orgView, unitView] });
    await page.addInitScript(value => localStorage.setItem("xlr8flo.theme", value), theme);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.goto("/");
    await expect(page.getByRole("figure", { name: "Infra weekly" }).locator("tbody tr").first()).toBeVisible();
    for (const summary of await page.getByText("About these figures").all()) await summary.click();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    await button(page, "Customise").click();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    await page.goto("/reporting/mine");
    await expect(page.getByRole("figure", { name: "Movement over time, your projects" }).locator("tbody tr").first()).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

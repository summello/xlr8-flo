import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Locator, type Page } from "@playwright/test";
import type { components } from "../../src/api/generated/schema";
import { project, secondActor, stubProjects, type Fixture } from "./projects-fixture";

type Definition = components["schemas"]["FieldDefinitionRead"];
const options = [{ code: "EU", label: "Europe" }, { code: "OLD", label: "Old region", retired: true }];

function field(key: string, field_type: string, label: string, validation: Definition["validation"] = {}): Definition {
  return {
    id: `66666666-6666-4666-8666-${String(key.length).padStart(12, "0")}`, document_type: "project", key, field_type, label,
    help_text: "Help.", required: false, default_value: null, validation, unit_id: null, effective_from: "2026-01-01", effective_to: null,
    display_order: 0, read_permission: null, edit_permission: null, searchable: true, reportable: false, sensitive: false, propagate_from: null,
    created_at: "2026-10-01T00:00:00Z", created_by: secondActor, retired_at: null, retired_by: null, version: 1, values_count: 1,
  };
}

const customFields = [
  field("capex", "money", "Capex", { currency: "USD" }),
  field("go_live", "date", "Go live"),
  field("flag", "boolean", "Flag"),
  field("regions", "multi_select", "Regions", { options }),
  field("cost_centre", "text", "Cost centre"),
];
const customValues = [{ id: project.id, values: { capex: { amount: "-1500.00", currency: "USD" }, go_live: "2026-03-15", flag: false, regions: ["EU", "OLD"] } }];
const stub = (page: Page, settings: Parameters<typeof stubProjects>[1] = {}) => stubProjects(page, { customFields, customValues, ...settings });
const cell = (page: Page, key: string) => page.locator(`[data-grid-row="0"] [data-column-id="cf.${key}"]`);
const lists = (state: Fixture) => state.requests.filter(r => r.path === "/api/v1/projects");
const panel = (page: Page) => page.getByText(/^Custom field filters \(\d\)$/);

async function addCostCentreFilter(page: Page, value: string) {
  await panel(page).click();
  await page.getByRole("button", { name: "Add filter" }).click();
  await page.getByLabel("Filter 1 field").selectOption("cost_centre");
  await page.getByLabel("Filter 1 operator").selectOption("prefix");
  await page.getByLabel("Filter 1 value").fill(value);
}

async function tabTo(page: Page, target: Locator) {
  for (let step = 0; step < 80; step++) {
    if (await target.evaluate(node => node === document.activeElement)) return;
    await page.keyboard.press("Tab");
  }
  await expect(target).toBeFocused();
}

test("custom columns show formatted money, dates, booleans and option labels", async ({ page }) => {
  const state = await stub(page);
  await page.goto("/projects");
  await expect(cell(page, "capex")).toContainText("(-1,500.00)");
  await expect(cell(page, "capex")).toContainText("USD");
  await expect(cell(page, "go_live")).toContainText("Mar 15, 2026");
  await expect(cell(page, "go_live").locator("span")).toHaveAttribute("title", "2026-03-15");
  await expect(cell(page, "flag")).toHaveText("No");
  await expect(cell(page, "regions")).toHaveText("Europe, Old region");
  await expect(cell(page, "cost_centre")).toHaveText("No value");
  await expect(page.getByRole("columnheader", { name: /Cost centre/ })).toBeVisible();
  expect(state.requests.find(r => r.path === "/api/v1/projects/custom-field-values")?.query.getAll("ids")).toEqual([project.id]);
  expect(lists(state).every(r => !r.query.has("cf"))).toBe(true);
});

test("Apply sends cf and restarts paging without the old cursor", async ({ page }) => {
  const state = await stub(page, { total: 120 });
  await page.goto("/projects");
  await page.getByRole("button", { name: "Load next 50" }).click();
  await expect(page.getByText("120 projects · 100 loaded")).toBeVisible();
  expect(lists(state).at(-1)?.query.get("cursor")).toBe("50");
  await addCostCentreFilter(page, "CC-1");
  await page.getByRole("button", { name: "Apply", exact: true }).click();
  await expect(page.getByText("120 projects · 50 loaded")).toBeVisible();
  expect(lists(state).at(-1)?.query.get("cf")).toBe(JSON.stringify([{ key: "cost_centre", prefix: "CC-1" }]));
  expect(lists(state).at(-1)?.query.has("cursor")).toBe(false);
  await expect(panel(page)).toHaveText("Custom field filters (1)");
  await page.getByRole("button", { name: "Remove filter 1" }).click();
  await page.getByRole("button", { name: "Apply", exact: true }).click();
  await expect(panel(page)).toHaveText("Custom field filters (0)");
  await expect.poll(() => lists(state).at(-1)?.query.has("cf")).toBe(false);
});

test("typed money and choice filters are sent in their wire shape", async ({ page }) => {
  const state = await stub(page);
  await page.goto("/projects");
  await panel(page).click();
  await page.getByRole("button", { name: "Add filter" }).click();
  await page.getByLabel("Filter 1 operator").selectOption("gte");
  await page.getByLabel("Filter 1 value").fill("1000.00");
  await page.getByRole("button", { name: "Add filter" }).click();
  await page.getByLabel("Filter 2 field").selectOption("flag");
  await page.getByRole("button", { name: "Add filter" }).click();
  await page.getByLabel("Filter 3 field").selectOption("regions");
  await page.getByRole("button", { name: "Add filter" }).click();
  await page.getByRole("button", { name: "Remove filter 4" }).click();
  await page.getByRole("button", { name: "Apply", exact: true }).click();
  await expect.poll(() => lists(state).at(-1)?.query.get("cf")).toBe(JSON.stringify([
    { key: "capex", gte: { amount: "1000.00", currency: "USD" } }, { key: "flag", eq: true }, { key: "regions", eq: "EU" },
  ]));
});

test("a saved view restores a hidden custom column and the filters after reload", async ({ page }) => {
  const state = await stub(page);
  await page.goto("/projects");
  await cell(page, "capex").waitFor();
  const header = page.getByRole("columnheader", { name: /Capex/ });
  // Keyboard: the existing resize handle covers a numeric header's menu button, and a one-row grid clips the panel.
  await header.getByLabel("Column options for Capex").press("Enter");
  await header.getByRole("menuitem", { name: "Hide column" }).press("Enter");
  await expect(cell(page, "capex")).toHaveCount(0);
  await addCostCentreFilter(page, "CC");
  await page.getByRole("button", { name: "Apply", exact: true }).click();
  await page.getByLabel("View name", { exact: true }).fill("Centres");
  await page.getByRole("button", { name: "Save view", exact: true }).click();
  await page.goto("/projects");
  await cell(page, "capex").waitFor();
  await page.getByLabel(/^Saved view\s*\*?$/).selectOption({ label: "Centres" });
  await expect(cell(page, "capex")).toHaveCount(0);
  await expect(panel(page)).toHaveText("Custom field filters (1)");
  await panel(page).click();
  await expect(page.getByLabel("Filter 1 value")).toHaveValue("CC");
  await expect(page.getByLabel("Filter 1 operator")).toHaveValue("prefix");
  await expect.poll(() => lists(state).at(-1)?.query.get("cf")).toBe(JSON.stringify([{ key: "cost_centre", prefix: "CC" }]));
});

test("a refused filter keeps the typed rows and shows why", async ({ page }) => {
  const state = await stub(page);
  state.refuseFilters = true;
  await page.goto("/projects");
  await addCostCentreFilter(page, "CC-9");
  await page.getByRole("button", { name: "Apply", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("secret cannot be used to filter this list.");
  await expect(page.getByLabel("Filter 1 value")).toHaveValue("CC-9");
  await expect(page.getByLabel("Filter 1 field")).toHaveValue("cost_centre");
});

test("a values failure keeps the rows and Try again refetches", async ({ page }) => {
  const state = await stub(page);
  state.fail.add("/api/v1/projects/custom-field-values");
  await page.goto("/projects");
  await expect(page.getByRole("status").filter({ hasText: "Custom field values could not be loaded." })).toBeVisible();
  await expect(page.locator("tr[data-grid-row]")).toHaveCount(1);
  await expect(cell(page, "flag")).toHaveText("");
  state.fail.clear();
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(cell(page, "flag")).toHaveText("No");
  await expect(page.getByText("Custom field values could not be loaded.")).toHaveCount(0);
});

test("keyboard only: add a filter, apply it, then reach a custom cell", async ({ page }) => {
  const state = await stub(page);
  await page.goto("/projects");
  await cell(page, "capex").waitFor();
  await tabTo(page, page.locator("summary").filter({ hasText: "Custom field filters" }));
  await page.keyboard.press("Enter");
  await tabTo(page, page.getByRole("button", { name: "Add filter" }));
  await page.keyboard.press("Enter");
  await expect(page.getByLabel("Filter 1 field")).toBeFocused();
  await page.keyboard.type("Cost");
  await expect(page.getByLabel("Filter 1 field")).toHaveValue("cost_centre");
  await page.keyboard.press("Tab");
  await page.keyboard.type("starts");
  await expect(page.getByLabel("Filter 1 operator")).toHaveValue("prefix");
  await page.keyboard.press("Tab");
  await page.keyboard.type("CC-1");
  await tabTo(page, page.getByRole("button", { name: "Apply", exact: true }));
  await page.keyboard.press("Enter");
  await expect.poll(() => lists(state).at(-1)?.query.get("cf")).toBe(JSON.stringify([{ key: "cost_centre", prefix: "CC-1" }]));
  await tabTo(page, page.locator('[data-grid-row="0"] td[tabindex="0"]'));
  await page.keyboard.press("End");
  await expect(cell(page, "cost_centre")).toBeFocused();
});

for (const theme of ["light", "dark"] as const) {
  test(`custom columns and the open filter panel pass axe in ${theme}`, async ({ page }) => {
    await page.addInitScript(t => localStorage.setItem("xlr8flo.theme", t), theme);
    await stub(page);
    await page.goto("/projects");
    await expect(cell(page, "flag")).toHaveText("No");
    await addCostCentreFilter(page, "CC");
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

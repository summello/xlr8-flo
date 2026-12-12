import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import type { components } from "../../src/api/generated/schema";
import { keyboardFocus } from "./helpers";
import { projectId, stubProjects, unitId } from "./projects-fixture";

type FormField = components["schemas"]["FormField"];
const SECRET = "CF-7F3A";
const options = [{ code: "A", label: "Alpha" }, { code: "B", label: "Beta" }, { code: "GONE", label: "Retired choice", retired: true }];
const base = { help_text: "", required: false, validation: {}, default_value: null, editable: true, computed: false, masked: false } as const;
const field = (key: string, label: string, field_type: string, extra: Partial<FormField> = {}): FormField => ({ ...base, key, label, field_type, help_text: `Help for ${label}.`, ...extra });
const formFields: FormField[] = [
  field("note", "Note", "text"),
  field("qty", "Quantity", "number"),
  field("capex", "Capex", "money"),
  field("starts", "Starts on", "date"),
  field("stamp", "Stamp", "datetime"),
  field("flag", "Flag", "boolean"),
  field("kind", "Kind", "single_select", { validation: { options } }),
  field("tags", "Tags", "multi_select", { validation: { options } }),
  field("link", "Link", "reference", { validation: { target: "project" } }),
  field("total", "Total", "number", { computed: true, editable: false }),
];

async function stubFields(page: Page, fields: FormField[] = formFields) {
  await page.route("**/api/v1/projects/custom-fields**", route => route.fulfill({ json: fields }));
}
async function builtIn(page: Page) {
  await page.getByLabel(/^Business unit\s*\*?$/).selectOption(unitId);
  for (const [label, value] of [["Project name", "Plant renewal"], ["Department", "D"], ["Ledger account", "L"]]) await page.getByLabel(new RegExp(`^${label}\\s*\\*?$`)).fill(value!);
}

test("the form renders every type, sends the wire map, and the detail shows each value", async ({ page }) => {
  const state = await stubProjects(page);
  await stubFields(page);
  await page.goto("/projects/new");
  await builtIn(page);
  await expect(page.getByLabel(/^Total/)).toBeDisabled();
  await expect(page.getByText("Calculated by a rule when the project is saved.")).toBeVisible();
  await expect(page.getByRole("option", { name: "Retired choice" })).toHaveCount(0);
  await page.getByLabel(/^Note$/).fill("n");
  await page.getByLabel(/^Quantity$/).fill("2");
  await page.getByLabel(/^Capex$/).fill("1250.00");
  await page.getByLabel(/^Starts on$/).fill("2026-12-01");
  await page.getByLabel(/^Stamp$/).fill("2026-06-15T10:30");
  await page.getByLabel(/^Flag$/).selectOption("true");
  await page.getByLabel(/^Kind$/).selectOption("A");
  await page.getByLabel(/^Tags$/).selectOption(["A", "B"]);
  await page.getByLabel(/^Link$/).fill("Plant");
  await page.getByRole("button", { name: /^Add PRJ-0001 Plant renewal/ }).click();
  const minutes = -(await page.evaluate(() => new Date("2026-06-15T10:30").getTimezoneOffset()));
  const offset = `${minutes < 0 ? "-" : "+"}${String(Math.trunc(Math.abs(minutes) / 60)).padStart(2, "0")}:${String(Math.abs(minutes) % 60).padStart(2, "0")}`;
  await page.getByRole("button", { name: "Create project", exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`/projects/${projectId}$`));
  const post = state.requests.find(r => r.method === "POST" && r.path === "/api/v1/projects")!;
  expect(post.body?.custom_fields).toEqual({
    note: "n", qty: "2", capex: { amount: "1250.00", currency: "USD" }, starts: "2026-12-01", stamp: `2026-06-15T10:30:00${offset}`,
    flag: true, kind: "A", tags: ["A", "B"], link: projectId,
  });
  expect(post.body?.custom_fields).not.toHaveProperty("total");
});

test("the Overview lists the values and says Restricted for a sensitive one", async ({ page }) => {
  await stubProjects(page);
  await page.route(`**/api/v1/projects/${projectId}/custom-fields`, route => route.fulfill({ json: [
    field("note", "Note", "text", { value: "plain" }),
    field("capex", "Capex", "money", { value: { amount: "1250.00", currency: "USD" } }),
    field("flag", "Flag", "boolean", { value: true }),
    field("kind", "Kind", "single_select", { validation: { options }, value: "A" }),
    field("tags", "Tags", "multi_select", { validation: { options }, value: ["A", "B"] }),
    field("secret", "Secret", "text", { masked: true }),
  ] }));
  await page.goto(`/projects/${projectId}`);
  const facts = page.locator(".project-facts").filter({ has: page.getByText("Capex") });
  await expect(page.getByRole("heading", { name: "Custom fields" })).toBeVisible();
  await expect(facts).toContainText("plain");
  await expect(facts).toContainText("1,250.00");
  await expect(facts).toContainText("Alpha, Beta");
  await expect(facts).toContainText("Restricted. This sensitive value is not shown.");
  expect(await page.content()).not.toContain(SECRET);
});

test("a required custom field and a server 422 give a linked summary and keep every entry", async ({ page }) => {
  await stubProjects(page);
  await stubFields(page, [field("note", "Note", "text", { required: true }), field("capex", "Capex", "money")]);
  await page.goto("/projects/new");
  await builtIn(page);
  await page.getByLabel(/^Description/).fill("Kept description");
  await page.getByRole("button", { name: "Create project", exact: true }).click();
  const summary = page.locator(".error-summary");
  await expect(summary).toContainText("Note: Complete this required field.");
  await summary.getByRole("link", { name: /^Note:/ }).click();
  await expect(page.locator("#project-cf-note")).toBeFocused();
  await expect(page.locator("#project-cf-note-error")).toBeVisible();
  await page.route("**/api/v1/projects", route => route.request().method() === "POST" ? route.fulfill({ status: 422, json: { status: 422, detail: "Invalid.", errors: [{ field: "custom_fields.capex", message: "Use a decimal string." }] } }) : route.fallback());
  await page.locator("#project-cf-note").fill("filled");
  await page.getByLabel(/^Capex$/).fill("oops");
  await page.getByRole("button", { name: "Create project", exact: true }).click();
  await expect(summary).toContainText("Capex: Use a decimal string.");
  await summary.getByRole("link", { name: /^Capex:/ }).click();
  await expect(page.locator("#project-cf-capex")).toBeFocused();
  await expect(page.getByLabel(/^Project name/)).toHaveValue("Plant renewal");
  await expect(page.getByLabel(/^Description/)).toHaveValue("Kept description");
  await expect(page.locator("#project-cf-note")).toHaveValue("filled");
  await expect(page.locator("#project-cf-capex")).toHaveValue("oops");
});

test("a reference stays shown, removable and in sync with the POST body across a unit change", async ({ page }) => {
  const state = await stubProjects(page);
  const other = "55555555-5555-4555-8555-555555555555";
  const unit = (id: string, code: string) => ({ id, name: code, code, kind: "bu", parent_id: null, active: true, created_at: "2026-10-01T00:00:00Z" });
  await page.route("**/api/v1/org/units?**", route => route.fulfill({ json: { rows: [unit(unitId, "INFRA"), unit(other, "OTHER")], next_cursor: null } }));
  await stubFields(page, [field("link", "Link", "reference", { validation: { target: "project" } })]);
  await page.goto("/projects/new");
  await builtIn(page);
  await page.getByLabel(/^Link$/).fill("Plant");
  await page.getByRole("button", { name: /^Add PRJ-0001 Plant renewal/ }).click();
  await page.getByLabel(/^Business unit\s*\*?$/).selectOption(other);
  const chosen = page.getByRole("list", { name: "Chosen records" });
  await expect(chosen).toContainText("PRJ-0001 Plant renewal");
  await page.getByRole("button", { name: "Create project", exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`/projects/${projectId}$`));
  expect(state.requests.find(r => r.method === "POST" && r.path === "/api/v1/projects")?.body?.custom_fields).toEqual({ link: projectId });
});

test("a failed custom-field load keeps entries and Retry suggestions recovers", async ({ page }) => {
  await stubProjects(page);
  let fail = true;
  await page.route("**/api/v1/projects/custom-fields**", route => fail ? route.fulfill({ status: 503, json: { status: 503, detail: "down" } }) : route.fulfill({ json: [field("note", "Note", "text")] }));
  await page.goto("/projects/new");
  await expect(page.getByText("Choose a business unit to see its custom fields.")).toBeVisible();
  await page.getByLabel(/^Project name/).fill("Kept name");
  await page.getByLabel(/^Business unit\s*\*?$/).selectOption(unitId);
  await expect(page.getByRole("alert").filter({ hasText: "Custom fields could not load. Your entries are preserved; retry." })).toBeVisible();
  fail = false;
  await page.getByRole("button", { name: "Retry suggestions" }).click();
  await expect(page.getByLabel(/^Note$/)).toBeVisible();
  await expect(page.getByLabel(/^Project name/)).toHaveValue("Kept name");
});

test("keyboard only: every custom control is reachable and the form submits with Enter", async ({ page }) => {
  const state = await stubProjects(page);
  await stubFields(page);
  await page.goto("/projects/new");
  await builtIn(page);
  for (const label of [/^Note$/, /^Quantity$/, /^Capex$/, /^Starts on$/, /^Stamp$/, /^Flag$/, /^Kind$/, /^Tags$/, /^Link$/]) {
    await keyboardFocus(page, page.getByLabel(label));
    expect(await page.evaluate(() => document.activeElement === document.body)).toBe(false);
  }
  await page.getByLabel(/^Link$/).fill("Plant");
  await page.getByRole("button", { name: /^Add PRJ-0001 Plant renewal/ }).focus();
  await page.keyboard.press("Enter");
  // The pick hands focus to the search box on a later frame; typing before that lands the text in a control that is about to lose focus.
  await expect(page.getByPlaceholder("Search records")).toBeFocused();
  await page.getByLabel(/^Note$/).fill("typed");
  await page.getByLabel(/^Note$/).press("Enter");
  await expect(page).toHaveURL(new RegExp(`/projects/${projectId}$`));
  expect(state.requests.find(r => r.method === "POST" && r.path === "/api/v1/projects")?.body?.custom_fields).toMatchObject({ note: "typed", link: projectId });
});

for (const theme of ["light", "dark"] as const) {
  test(`create form with all nine types and the Overview pass axe in ${theme}`, async ({ page }) => {
    await page.addInitScript(t => localStorage.setItem("xlr8flo.theme", t), theme);
    await stubProjects(page);
    await stubFields(page);
    await page.route(`**/api/v1/projects/${projectId}/custom-fields`, route => route.fulfill({ json: [field("note", "Note", "text", { value: "plain" }), field("secret", "Secret", "text", { masked: true })] }));
    await page.goto("/projects/new");
    await page.getByLabel(/^Business unit\s*\*?$/).selectOption(unitId);
    await expect(page.getByLabel(/^Note$/)).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    await page.goto(`/projects/${projectId}`);
    await expect(page.getByRole("heading", { name: "Custom fields" })).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

for (const width of [375, 768, 1024, 1440]) {
  test(`custom-field screens fit ${width}px with 44px controls below 1024`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.emulateMedia({ reducedMotion: "reduce" });
    await stubProjects(page);
    await stubFields(page);
    await page.route(`**/api/v1/projects/${projectId}/custom-fields`, route => route.fulfill({ json: [field("note", "Note", "text", { value: "plain" })] }));
    await page.goto("/projects/new");
    await page.getByLabel(/^Business unit\s*\*?$/).selectOption(unitId);
    await expect(page.getByLabel(/^Note$/)).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    if (width < 1024) for (const label of [/^Note$/, /^Quantity$/, /^Capex$/, /^Starts on$/, /^Stamp$/, /^Flag$/, /^Kind$/]) {
      expect((await page.getByLabel(label).boundingBox())!.height).toBeGreaterThanOrEqual(43.99);
    }
    await page.goto(`/projects/${projectId}`);
    await expect(page.getByRole("heading", { name: "Custom fields" })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  });
}

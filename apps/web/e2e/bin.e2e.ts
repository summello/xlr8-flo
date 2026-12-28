import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { keyboardFocus } from "../tests/e2e/helpers";

// E30-S03: the Bin against a stubbed API.
const ID = "11111111-1111-4111-8111-111111111111";
const WORKFLOW = "22222222-2222-4222-8222-222222222222";

const rows = [
  { type: "requisition", id: ID, workflow_version: null, number: "REQ-000007", title: "Forklift", deleted_by: ID, deleted_by_name: "Dana Reyes", deleted_at: "2026-12-20T10:00:00Z", lock_version: 4 },
  { type: "workflow_version", id: WORKFLOW, workflow_version: 2, number: null, title: "Capital review", deleted_by: null, deleted_by_name: null, deleted_at: null, lock_version: 3 },
];

const json = (body: unknown, status = 200) => ({ status, contentType: "application/json", body: JSON.stringify(body) });

async function stub(page: Page) {
  const sent: { url: string; match: string | undefined; key: string | undefined; body: unknown }[] = [];
  let left = rows;
  // The shell's own reads; routes registered later win, so the Bin stub below overrides this.
  await page.route("**/api/v1/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    return route.fulfill(json(path === "/api/v1/auth/organizations" ? { items: [], current_org_id: ID } : []));
  });
  await page.route("**/api/v1/bin**", (route) => {
    const request = route.request();
    if (request.method() === "GET") {
      const type = new URL(request.url()).searchParams.get("type");
      return route.fulfill(json({ rows: left.filter((row) => !type || row.type === type), next_cursor: null }));
    }
    sent.push({ url: new URL(request.url()).pathname, match: request.headers()["if-match"], key: request.headers()["idempotency-key"], body: request.postDataJSON() });
    const done = left.find((row) => request.url().includes(row.id))!;
    left = left.filter((row) => row !== done);
    return route.fulfill(json({ type: done.type, id: done.id, workflow_version: done.workflow_version, workflow_retired: done.type === "workflow_version" }));
  });
  return sent;
}

const axe = async (page: Page) => expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

test("filter, restore and follow the link to the draft", async ({ page }) => {
  const sent = await stub(page);
  await page.goto("/bin");
  await expect(page.getByRole("heading", { level: 1, name: "Bin" })).toBeVisible();
  await expect(page.getByRole("row")).toHaveCount(3);
  await expect(page.getByRole("row").nth(2)).toContainText("Not recorded");
  await page.getByLabel("Type filter").selectOption("requisition");
  await expect(page.getByRole("row")).toHaveCount(2);
  await page.getByRole("button", { name: "Restore REQ-000007 Forklift" }).click();
  await expect(page.getByText("REQ-000007 Forklift restored as a draft.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Open the draft" })).toHaveAttribute("href", `/requisitions/${ID}`);
  await expect(page.getByText("No deleted drafts of this type.")).toBeVisible();
  expect(sent).toHaveLength(1);
  expect(sent[0]).toMatchObject({ url: `/api/v1/bin/requisition/${ID}/restore`, match: "4", body: { workflow_version: null } });
  expect(sent[0]!.key).toBeTruthy();
});

test("keyboard only: restore a workflow draft that stays retired", async ({ page }) => {
  const sent = await stub(page);
  await page.goto("/bin");
  const button = page.getByRole("button", { name: "Restore Capital review (version 2)" });
  await keyboardFocus(page, button);
  await page.keyboard.press("Enter");
  await expect(page.getByText("This workflow is still retired.")).toBeVisible();
  await expect(page.getByRole("row")).toHaveCount(2);
  // The row left with its button: focus stays on the message, and the link is next.
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Open the draft" })).toBeFocused();
  expect(sent[0]).toMatchObject({ match: "3", body: { workflow_version: 2 } });
});

test("a refused restore keeps the reason and the keyboard, and asks for the list again", async ({ page }) => {
  await stub(page);
  let lists = 0;
  page.on("request", (request) => { if (request.method() === "GET" && new URL(request.url()).pathname === "/api/v1/bin") lists += 1; });
  await page.route("**/api/v1/bin/**", (route) => route.fulfill({ ...json({ title: "Conflict", status: 409, detail: "Its project is deleted. Restore the project first, then this draft." }, 409), headers: { "X-Correlation-ID": "the-refusal" } }));
  await page.goto("/bin");
  await keyboardFocus(page, page.getByRole("button", { name: "Restore REQ-000007 Forklift" }));
  const before = lists;
  await page.keyboard.press("Enter");
  await expect(page.getByRole("alert")).toContainText("Restore the project first");
  await expect(page.getByRole("alert")).toBeFocused();
  await expect.poll(() => lists).toBe(before + 1);
  await expect(page.getByRole("alert")).toContainText("Reference the-refusal");
  await expect(page.getByRole("alert")).toContainText("Restore the project first");
  await expect(page.getByRole("row")).toHaveCount(3);
});

test("the Restore button fits its label at 1280px", async ({ page }) => {
  await stub(page);
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto("/bin");
  const box = (await page.getByRole("button", { name: "Restore REQ-000007 Forklift" }).boundingBox())!;
  expect(box.width).toBeGreaterThan(box.height);
});

test("an error keeps a way back", async ({ page }) => {
  let status = 503;
  await stub(page);
  await page.route("**/api/v1/bin", (route) => status === 503 ? route.fulfill(json({ title: "x", status }, status)) : route.fallback());
  await page.goto("/bin");
  await expect(page.getByRole("alert")).toContainText("Loading the Bin failed.");
  status = 200;
  await page.getByRole("button", { name: "Try Again" }).click();
  await expect(page.getByRole("row")).toHaveCount(3);
});

for (const theme of ["light", "dark"] as const) {
  test(`${theme}: axe, and no sideways scroll at 375px`, async ({ page }) => {
    await page.addInitScript((value) => localStorage.setItem("xlr8flo.theme", value), theme);
    await stub(page);
    await page.goto("/bin");
    await expect(page.getByRole("row")).toHaveCount(3);
    await axe(page);
    await page.setViewportSize({ width: 375, height: 800 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);
    // The page only: below 1024px the shell's search button has no name, on every screen.
    expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);
  });
}

test("a filter whose request fails does not keep the other type's rows", async ({ page }) => {
  await stub(page);
  await page.route("**/api/v1/bin?type=project*", (route) => route.fulfill(json({ title: "x", status: 503 }, 503)));
  await page.goto("/bin");
  await expect(page.getByRole("row")).toHaveCount(3);
  await page.getByLabel("Type filter").selectOption("project");
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page.getByRole("button", { name: /^Restore / })).toHaveCount(0);
  await page.getByLabel("Type filter").selectOption("requisition");
  await expect(page.getByRole("button", { name: "Restore REQ-000007 Forklift" })).toBeVisible();
});

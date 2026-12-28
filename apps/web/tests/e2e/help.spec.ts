import { expect, test, type Page } from "@playwright/test";

import { bearer, stubInvitation } from "../a11y/invitation-fixture";
import { evidence, clear, inboxRow, poRow, stubApprovals } from "./approvals-fixture";
import { stubDashboard } from "./dashboard-fixture";
import { keyboardFocus } from "./helpers";
import { poId, stubPo } from "./po-screens-fixture";
import { projectId, stubProjects } from "./projects-fixture";
import { reqId, requisition, stubRequisitions } from "./requisitions-fixture";
import { stubVendors, vendorId } from "./vendors-fixture";

async function stubReq(page: Page) {
  const state = await stubRequisitions(page, { row: requisition() });
  state.list = [requisition()];
}

// the check runs beside other worktrees; give a loaded machine room
test.setTimeout(90_000);

const bubble = (page: Page) => page.locator(".help-bubble").getByRole("status");

async function stubRfqList(page: Page) {
  const row = (id: string, number: string) => ({ id, number, title: "Centrifugal pumps", status: "published", unit_id: projectId, owner_email: "buyer@example.test", deadline_at: "2030-01-01T00:00:00Z", deadline_tz: "UTC", invitee_count: 1, requisition_numbers: ["REQ-0042"], bids_received: 0 });
  await page.route("**/api/v1/**", async route => {
    const path = new URL(route.request().url()).pathname;
    const send = (body: unknown) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
    if (path === "/api/v1/auth/sessions" || path === "/api/v1/master/currency") return send([]);
    if (path === "/api/v1/auth/me") return send({ identity_id: projectId });
    if (path === "/api/v1/auth/organizations") return send({ items: [], current_org_id: projectId });
    if (path === "/api/v1/sourcing/rfqs") return send({ rows: [row("11111111-1111-4111-8111-111111111111", "RFQ-0001")], next_cursor: null, counts: { drafts: 0, open: 1, evaluating: 0, awarded: 0, all: 1 } });
    return route.fulfill({ status: 404, contentType: "application/problem+json", body: "{}" });
  });
}

test("keyboard only: dashboard KPI help opens, is announced, Esc closes and returns focus", async ({ page }) => {
  await stubDashboard(page);
  await page.goto(`/projects/${projectId}/dashboard`);
  const trigger = page.getByRole("button", { name: "About Commitment" });
  await expect(trigger).toBeVisible();
  await keyboardFocus(page, trigger);
  await page.keyboard.press("Enter");
  await expect(trigger).toHaveAttribute("aria-expanded", "true");
  await expect(bubble(page)).toContainText("Money on issued purchase orders");
  await page.keyboard.press("Escape");
  await expect(bubble(page)).toHaveCount(0);
  await expect(trigger).toBeFocused();
});

test("keyboard only: a grid column header", async ({ page }) => {
  await stubReq(page);
  await page.goto("/requisitions");
  const status = page.locator("th").getByRole("button", { name: "About Status" });
  await expect(status).toBeVisible();
  await keyboardFocus(page, status);
  await page.keyboard.press("Space");
  await expect(bubble(page)).toContainText("life cycle");
  await page.keyboard.press("Escape");
  await expect(bubble(page)).toHaveCount(0);
  await expect(status).toBeFocused();
});

test("keyboard only: a requisition key/value pair", async ({ page }) => {
  await stubReq(page);
  await page.goto(`/requisitions/${reqId}`);
  await page.waitForLoadState("networkidle");
  const neededBy = page.getByRole("button", { name: "About Needed by" });
  await expect(neededBy).toBeVisible();
  await keyboardFocus(page, neededBy);
  await page.keyboard.press("Enter");
  await expect(bubble(page)).toContainText("needs the goods");
  await page.keyboard.press("Escape");
  await expect(bubble(page)).toHaveCount(0);
  await expect(neededBy).toBeFocused();
});

test("a late scroll event leaves the bubble open; scrolling its button away closes it", async ({ page }) => {
  await stubDashboard(page);
  await page.goto(`/projects/${projectId}/dashboard`);
  await page.getByRole("button", { name: "About Commitment" }).click();
  await expect(bubble(page)).toHaveCount(1);
  await page.evaluate(() => new Promise((done) => { window.dispatchEvent(new Event("scroll")); requestAnimationFrame(() => requestAnimationFrame(done)); }));
  await expect(bubble(page)).toHaveCount(1);
  await page.mouse.wheel(0, 200);
  await expect(bubble(page)).toHaveCount(0);
});

test("outside click closes and opening a second closes the first", async ({ page }) => {
  await stubDashboard(page);
  await page.goto(`/projects/${projectId}/dashboard`);
  await page.getByRole("button", { name: "About Commitment" }).click();
  await expect(bubble(page)).toHaveCount(1);
  await page.getByRole("button", { name: "About Actual" }).click();
  await expect(bubble(page)).toHaveCount(1);
  await expect(bubble(page)).toContainText("Spend recorded");
  await page.mouse.click(2, 2);
  await expect(bubble(page)).toHaveCount(0);
});

test("375px: bubble stays inside the viewport, no horizontal scroll, 44px hit area", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await stubDashboard(page);
  await page.goto(`/projects/${projectId}/dashboard`);
  const trigger = page.getByRole("button", { name: "About Consumption" });
  const hit = await trigger.boundingBox();
  expect(hit!.width).toBeGreaterThanOrEqual(43.99);
  expect(hit!.height).toBeGreaterThanOrEqual(43.99);
  await trigger.click();
  await expect(bubble(page)).toBeVisible();
  const box = await page.locator(".help-bubble").boundingBox();
  expect(box!.x).toBeGreaterThanOrEqual(0);
  expect(box!.x + box!.width).toBeLessThanOrEqual(375);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("reduced motion: the bubble appears without a transform", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await stubDashboard(page);
  await page.goto(`/projects/${projectId}/dashboard`);
  await page.getByRole("button", { name: "About Commitment" }).click();
  await expect(bubble(page)).toBeVisible();
  expect(await bubble(page).evaluate(node => getComputedStyle(node).transform)).toBe("none");
});

test("KPI cards hold no interactive element inside their link", async ({ page }) => {
  await stubDashboard(page);
  await page.goto(`/projects/${projectId}/dashboard`);
  await expect(page.locator("a.dashboard-kpi").first()).toBeVisible();
  await expect(page.locator("a.dashboard-kpi button, a.dashboard-kpi .help-tip")).toHaveCount(0);
  await expect(page.locator(".dashboard-kpi-card > .help-tip")).toHaveCount(7);
});

// One trigger per column header whose meta.help is non-null, none where it is null.
const NULL_HELP = { requisitions: ["Number", "Title"], projects: ["Number", "Name"], "purchase orders": ["PO Number"], rfqs: ["Number", "Title"] };
const grids: [keyof typeof NULL_HELP, string, (page: Page) => Promise<unknown>][] = [
  ["requisitions", "/requisitions", stubReq],
  ["projects", "/projects", stubProjects],
  ["purchase orders", "/purchase-orders", stubPo],
  ["rfqs", "/sourcing/rfqs", stubRfqList],
];
for (const [name, path, stub] of grids) {
  test(`${name} grid: a help trigger on every column header with help, none without`, async ({ page }) => {
    await stub(page);
    await page.goto(path);
    await expect(page.locator("thead th[scope=col]").first()).toBeVisible();
    await page.waitForLoadState("networkidle");
    const headers = await page.locator("thead th[scope=col]").evaluateAll(nodes => nodes.map(node => ({ text: node.querySelector(".grid-sort-button, .grid-header-label")?.textContent ?? "", tips: node.querySelectorAll(".help-tip").length })));
    expect(headers.length).toBeGreaterThan(2);
    for (const header of headers) {
      const without = NULL_HELP[name].some(label => header.text.trim() === label);
      expect(header.tips, header.text).toBe(without ? 0 : 1);
    }
  });
}

// E17-S09: every <dl> term on the remaining detail screens carries one trigger, bar the labels named null.
async function openPoTask(page: Page) {
  const state = await stubApprovals(page);
  state.pending = [poRow, inboxRow(2)];
  state.evidence[poRow.instance_id] = evidence(clear);
  await page.goto("/approvals");
  await page.getByRole("button", { name: /Purchase order PO-00001/ }).first().click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole("region", { name: "Purchase Order Evidence" })).toBeVisible();
  return dialog;
}
const sweep = async (scope: Page | ReturnType<Page["getByRole"]>, nullList: string[]) => {
  await expect(scope.locator("dl dt").first()).toBeVisible();
  const terms = await scope.locator("dl dt").evaluateAll(nodes => nodes.map(node => ({ text: (node.firstChild?.textContent ?? "").trim() || node.textContent?.trim() || "", tips: node.querySelectorAll(".help-tip").length })));
  expect(terms.length).toBeGreaterThan(1);
  for (const term of terms) expect(term.tips, term.text).toBe(nullList.includes(term.text) ? 0 : 1);
};

test("PO detail: every key/value term carries help", async ({ page }) => {
  await stubPo(page);
  await page.goto(`/purchase-orders/${poId}`);
  await expect(page.getByText("Budget Summary")).toBeVisible();
  await page.waitForLoadState("networkidle");
  await expect(page.getByRole("button", { name: "About Available After Issue" })).toBeVisible();
  await sweep(page, []);
});

test("vendor detail: every key/value term carries help", async ({ page }) => {
  await stubVendors(page);
  await page.goto(`/vendors/${vendorId}`);
  await page.waitForLoadState("networkidle");
  await sweep(page, []);
});

test("approval PO evidence: every key/value term in the dialog carries help", async ({ page }) => {
  await sweep(await openPoTask(page), []);
});

test("invitation: every key/value term carries help, bar Invited By", async ({ page }) => {
  await stubInvitation(page);
  await page.goto(`/invite/${bearer}`);
  await sweep(page, ["Invited By"]);
});

test("keyboard only: PO detail budget term", async ({ page }) => {
  await stubPo(page);
  await page.goto(`/purchase-orders/${poId}`);
  await page.waitForLoadState("networkidle");
  const trigger = page.getByRole("button", { name: "About Available After Issue" });
  await expect(trigger).toBeVisible();
  await keyboardFocus(page, trigger);
  await page.keyboard.press("Enter");
  await expect(bubble(page)).toContainText("already out of it");
  await page.keyboard.press("Escape");
  await expect(bubble(page)).toHaveCount(0);
  await expect(trigger).toBeFocused();
});

test("keyboard only: inside a dialog Esc closes the bubble, not the dialog", async ({ page }) => {
  const dialog = await openPoTask(page);
  const trigger = dialog.getByRole("button", { name: "About Award basis" });
  await keyboardFocus(page, trigger);
  await page.keyboard.press("Enter");
  await expect(bubble(page)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(bubble(page)).toHaveCount(0);
  await expect(dialog).toBeVisible();
  await expect(trigger).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
});

test("keyboard only: invitation, before sign-in", async ({ page }) => {
  await stubInvitation(page);
  await page.goto(`/invite/${bearer}`);
  const trigger = page.getByRole("button", { name: "About Your Role" });
  await expect(trigger).toBeVisible();
  await keyboardFocus(page, trigger);
  await page.keyboard.press("Space");
  await expect(bubble(page)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(bubble(page)).toHaveCount(0);
  await expect(trigger).toBeFocused();
});

test("vendor detail: the fact grid still lays label and value side by side", async ({ page }) => {
  await stubVendors(page);
  await page.goto(`/vendors/${vendorId}`);
  const dt = page.locator(".vendor-facts dt", { hasText: "Created by" });
  await expect(dt).toBeVisible();
  const dd = dt.locator("xpath=following-sibling::dd[1]");
  const [a, b] = [await dt.boundingBox(), await dd.boundingBox()];
  expect(Math.abs(a!.y - b!.y)).toBeLessThanOrEqual(1);
});

for (const [name, open] of [
  ["vendor detail", async (page: Page) => { await stubVendors(page); await page.goto(`/vendors/${vendorId}`); }],
  ["invitation", async (page: Page) => { await stubInvitation(page); await page.goto(`/invite/${bearer}`); }],
] as const) {
  test(`375px: ${name} bubble stays inside the viewport`, async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await open(page);
    await page.waitForLoadState("networkidle");
    await page.locator(".help-tip").first().click();
    await expect(bubble(page)).toBeVisible();
    const box = await page.locator(".help-bubble").boundingBox();
    expect(box!.x).toBeGreaterThanOrEqual(0);
    expect(box!.x + box!.width).toBeLessThanOrEqual(375);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  });
}

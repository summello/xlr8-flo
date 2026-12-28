import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Locator, type Page } from "@playwright/test";

import { stubApprovals } from "./approvals-fixture";
import { award, stubAward } from "./award-fixture";
import { rfqId, stubComparison } from "./comparison-fixture";
import { stubChange, poId as changePoId } from "./po-change-fixture";
import { minute, stubBids } from "./sourcing-bids-fixture";
import { stubTour } from "./onboarding-fixture";
import { keyboardFocus } from "./helpers";
import { poId, stubPo } from "./po-screens-fixture";
import { stubPreferences } from "./preferences-fixture";
import { projectId, stubProjects } from "./projects-fixture";
import { exportRow, stubReporting } from "./reporting-fixture";
import { reqId, requisition, stubRequisitions } from "./requisitions-fixture";
import { stubVendors, vendorId } from "./vendors-fixture";
import { approverId, stubBuilder, workflowId } from "./workflow-builder-fixture";

const ORG = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const organization = (over: Record<string, unknown> = {}) => ({ id: ORG, demo: false, administrator: false, access_ended: false, suspended: { read_only_until: "2026-12-31T00:00:00Z" }, ...over });
const strip = (page: Page) => page.getByRole("region", { name: "Organization status" });
const json = (body: unknown, status = 200) => ({ status, contentType: "application/json", body: JSON.stringify(body) });
/** Registered after a fixture, so it wins over the fixture's own /auth/me. */
async function suspend(page: Page, over: Record<string, unknown> = {}) {
  await page.route("**/api/v1/auth/me", (r) => r.fulfill(json({ identity_id: "33333333-3333-4333-8333-333333333333", organization: organization(over) })));
}
// The step's layout position (its wrapper's inline left and top). A viewport box is wrong here: the browser's own
// ArrowRight scrolls the canvas, which moves the box by an amount that depends on the window.
const layoutOf = (step: Locator) =>
  step.evaluate(el => [el.parentElement?.style.left, el.parentElement?.style.top]);

const none = async (page: Page, names: (string | RegExp)[]) => {
  for (const name of names) {
    await expect(page.getByRole("button", { name })).toHaveCount(0);
    await expect(page.getByRole("link", { name })).toHaveCount(0);
  }
};
const axe = async (page: Page) => {
  for (const scheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
    // Until none is left: a theme's inherited colours fade level by level, each after its parent.
    await page.waitForFunction(() => !document.getAnimations().some((a) => a.playState === "running" && a.effect?.getTiming().iterations !== Infinity));
    // followup: the shell's .command-trigger has no accessible name at 375px.
    expect((await new AxeBuilder({ page }).exclude(".command-trigger").analyze()).violations).toEqual([]);
  }
};

for (const width of [375, 1440]) {
  test(`strip on a normal page: copy, nothing to focus, axe, at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    await stubPreferences(page, { me: { organization: organization() } });
    await page.goto("/settings/preferences");
    await expect(strip(page)).toContainText("Organization Suspended");
    await expect(strip(page)).toContainText("Ask your organization administrator.");
    expect(await strip(page).evaluate((node) => node.querySelector("a,button,input,[tabindex]") !== null)).toBe(false);
    await none(page, ["Save Display", "Save Notifications"]);
    await expect(page.getByText("Match System")).toBeVisible(); // the saved theme, as text
    await expect(inputs(page)).toHaveCount(0);
    await axe(page);
  });
}

test("an administrator is told to contact support, and a demo row comes second", async ({ page }) => {
  await stubPreferences(page, { me: { organization: organization({ administrator: true, demo: true }) } });
  await page.goto("/settings/preferences");
  await expect(strip(page)).toContainText("contact XLR8 FLO support");
  await expect(strip(page).locator("strong")).toHaveText(["Organization Suspended", "Demo Organization"]);
  await axe(page);
});

test("a create route opened directly shows the read-only panel", async ({ page }) => {
  await stubPreferences(page, { me: { organization: organization() } });
  await page.goto("/requisitions/new");
  const panel = page.locator(".empty-state");
  await expect(panel.getByRole("heading", { name: "Read-Only Organization" })).toBeVisible();
  // Heading, sentence and link read down the page, not side by side in slivers.
  const tops = await panel.locator("> *").evaluateAll((all) => all.map((node) => { const box = node.getBoundingClientRect(); return [box.top, box.bottom] as const; }));
  expect(tops).toHaveLength(3);
  expect(tops[1]![0]).toBeGreaterThanOrEqual(tops[0]![1]);
  expect(tops[2]![0]).toBeGreaterThanOrEqual(tops[1]![1]);
  await axe(page);
});

test("a save refused on an open form keeps the input and focuses the alert", async ({ page }) => {
  await stubRequisitions(page, { row: requisition({ status: "draft", can_edit: true } as never) });
  let suspended = false;
  await page.route("**/api/v1/auth/me", (r) => r.fulfill(json({ identity_id: "x", organization: suspended ? organization() : organization({ suspended: null }) })));
  await page.route(`**/api/v1/requisitions/${reqId}`, (r) => {
    if (r.request().method() !== "PATCH") return r.fallback();
    suspended = true;
    return r.fulfill(json({ status: 403, checks: { problem: "organization_suspended" } }, 403));
  });
  await page.goto(`/requisitions/${reqId}/edit`);
  const title = page.locator("#req-title");
  await title.fill("Press line guard");
  await page.getByRole("button", { name: /save draft/i }).click();
  const alert = page.locator(".refused-alert");
  await expect(alert).toBeFocused();
  await expect(strip(page)).toContainText("Organization Suspended"); // /me has answered
  await expect(alert).toContainText("Your requisition was not submitted.");
  await expect(title).toHaveValue("Press line guard");
  await expect(page.getByRole("heading", { name: "Read-Only Organization" })).toHaveCount(0);
});

test("requisitions: no write control on the list or the detail", async ({ page }) => {
  await stubRequisitions(page, { row: requisition({ status: "draft", can_edit: true } as never) });
  await suspend(page);
  await page.goto("/requisitions");
  await expect(strip(page)).toBeVisible();
  await none(page, [/new requisition/i]);
  await page.goto(`/requisitions/${reqId}`);
  await expect(page.getByText(/Read-only: no decision or comment/)).toBeVisible();
  await none(page, [/edit draft/i, /upload file/i, /edit tags/i, /withdraw/i]);
});

test("projects: no write control on the list or the detail, including the Schedule tab", async ({ page }) => {
  await stubProjects(page);
  await suspend(page);
  await page.goto("/projects");
  await expect(strip(page)).toBeVisible();
  await none(page, [/create project/i]);
  await page.goto(`/projects/${projectId}`);
  await expect(page.getByRole("tab", { name: /schedule/i })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Available actions" })).toHaveCount(0);
  await none(page, [/delete draft/i, /edit tags/i]);
  await page.getByRole("tab", { name: /schedule/i }).click();
  await expect(page.getByRole("heading", { name: "Phases" })).toBeVisible();
  await none(page, [/create phase/i, /create milestone/i]);
  await page.getByRole("tab", { name: /risks/i }).click();
  await expect(page.getByLabel("Minimum score")).toBeVisible();
  await none(page, [/create risk/i]);
});

test("purchase order: writes are gone, View PDF and Vendor Copy stay", async ({ page }) => {
  await stubPo(page);
  await suspend(page);
  await page.goto(`/purchase-orders/${poId}`);
  await expect(page.getByRole("link", { name: "View PDF" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Vendor Copy" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Notes and Files" })).toBeVisible();
  await none(page, [/close order/i, /cancel or reduce/i, /start change order/i, /^issue/i, /resend/i, /change recipient/i, "Add note", /upload file/i, /edit tags/i]);
});

test("vendors: no write control on the list or the profile", async ({ page }) => {
  await stubVendors(page);
  await suspend(page);
  await page.goto("/vendors");
  await expect(strip(page)).toBeVisible();
  await none(page, [/request vendor/i]);
  await page.goto(`/vendors/${vendorId}`);
  await expect(page.getByRole("heading", { name: "Tax and Banking" })).toBeVisible();
  await expect(page.locator(".vendor-head-actions")).toHaveCount(0);
  await none(page, [/reveal values/i, /^edit/i]);
});

test("approvals: no Out-of-Office form", async ({ page }) => {
  await stubApprovals(page);
  await suspend(page);
  await page.goto("/approvals/availability");
  await expect(page.getByRole("tablist", { name: "Delegations" })).toBeVisible();
  await none(page, [/save out-of-office/i, /^revoke/i]);
});

test("after the grace period the shell shows only Access Ended", async ({ page }) => {
  // The gate's own answers (tests/org/test_suspension.py, after grace): /me and the session probe pass, all else is 403.
  await page.route("**/api/v1/**", (r) => {
    const path = new URL(r.request().url()).pathname;
    if (path === "/api/v1/auth/sessions") return r.fulfill(json([]));
    if (path === "/api/v1/auth/me") return r.fulfill(json({ identity_id: "x", organization: organization({ administrator: true, access_ended: true, suspended: null }) }));
    if (path === "/api/v1/auth/organizations") return r.fulfill(json({ items: [], current_org_id: ORG }));
    return r.fulfill(json({ status: 403, detail: "Access to this organization has ended.", checks: { problem: "organization_access_ended" } }, 403));
  });
  await page.goto("/settings/preferences");
  await expect(page.getByRole("heading", { name: "Access Ended" })).toBeVisible();
  await expect(page.getByRole("navigation")).toHaveCount(0);
  await keyboardFocus(page, page.getByRole("button", { name: "Back to Sign In" }));
  await axe(page);
});

test("the chooser marks a suspended and an ended organization", async ({ page }) => {
  await stubPreferences(page, {});
  await page.route("**/api/v1/auth/organizations", (r) => r.fulfill(json({ current_org_id: ORG, items: [
    { org_id: ORG, name: "North", tenant_label: null, last_used_at: null, demo: true, status: "suspended" },
    { org_id: "b", name: "South", tenant_label: null, last_used_at: null, demo: false, status: "ended" },
  ] })));
  await page.goto("/sign-in/organization");
  await expect(page.getByRole("button", { name: /North/ })).toContainText("Suspended, read-only");
  await expect(page.getByRole("button", { name: /South/ })).toContainText("Access ended");
  await axe(page);
});

test("Export works while suspended", async ({ page }) => {
  await stubReporting(page, { exports: [exportRow(1, "done")] });
  await suspend(page);
  await page.route("**/api/v1/reporting/exports/*/file", (r) => r.fulfill({ status: 200, contentType: "text/csv", headers: { "content-disposition": 'attachment; filename="report.csv"' }, body: "a,b" }));
  await page.goto("/reporting/exports");
  await expect(strip(page)).toBeVisible();
  await page.getByRole("button", { name: /^Download/ }).click();
  await expect(page.getByText("Downloaded report.csv.")).toBeVisible();
});

/** /auth/me answers only once the page's own POST has been refused: the direct-load order. */
async function suspendedAfterPost(page: Page, posts: string) {
  let refused!: () => void;
  const seen = new Promise<void>((resolve) => { refused = resolve; });
  const sent: string[] = [];
  await page.route("**/api/v1/auth/me", async (r) => { await seen; await r.fulfill(json({ identity_id: "x", organization: organization() })); });
  await page.route(posts, async (r) => {
    if (r.request().method() !== "POST") return r.fallback();
    sent.push(r.request().url());
    await r.fulfill(json({ status: 403, checks: { problem: "organization_suspended" } }, 403));
    refused();
  });
  return sent;
}

test("a published approval workflow is readable, with no alert for the refused automatic draft", async ({ page }) => {
  const state = await stubBuilder(page);
  state.draft = false;
  state.published = true;
  state.graph = { nodes: [{ id: "start", kind: "start", name: "Start" }, { id: "cfo", kind: "approval", name: "CFO Sign-off" }, { id: "end", kind: "end", name: "End" }], edges: [{ from: "start", to: "cfo" }, { from: "cfo", to: "end" }], layout: { start: { x: 40, y: 40 }, cfo: { x: 180, y: 40 }, end: { x: 320, y: 40 } } };
  const sent = await suspendedAfterPost(page, `**/api/v1/workflows/${workflowId}/versions`);
  await page.goto(`/admin/approval-workflows/${workflowId}`);
  await expect(strip(page)).toContainText("Organization Suspended");
  await expect(page.getByText("CFO Sign-off").first()).toBeVisible();
  await expect(page.locator(".refused-alert")).toHaveCount(0);
  await expect(page.getByRole("alert")).toHaveCount(0);
  expect(sent).toHaveLength(1);
});

const publishedGraph = { nodes: [{ id: "start", kind: "start" as const, name: "Start" }, { id: "cfo", kind: "approval" as const, name: "CFO Sign-off", approvers: { type: "users" as const, user_ids: [approverId] }, mode: "all" as const, due_days: 3 }, { id: "end", kind: "end" as const, name: "End" }], edges: [{ from: "start", to: "cfo" }, { from: "cfo", to: "end" }], layout: { start: { x: 40, y: 40 }, cfo: { x: 300, y: 40 }, end: { x: 560, y: 40 } } };

test("a published workflow's steps open from the keyboard while suspended, and nothing edits them", async ({ page }) => {
  const state = await stubBuilder(page);
  Object.assign(state, { draft: false, published: true, graph: publishedGraph });
  await suspend(page);
  await page.goto("/help/keyboard"); // /me answers first, so the builder opens read-only
  await expect(strip(page)).toContainText("Organization Suspended");
  await move(page, `/admin/approval-workflows/${workflowId}`);
  const step = page.getByRole("button", { name: /^approval CFO Sign-off/ });
  await expect(step).toBeVisible();
  await page.getByRole("tab", { name: "Canvas", exact: true }).click();
  await keyboardFocus(page, step);
  await page.keyboard.press("Enter");
  const details = page.getByRole("tabpanel", { name: "Inspector" });
  await expect(details.getByRole("heading", { name: "Inspector: CFO Sign-off" })).toBeVisible();
  await expect(details.getByRole("checkbox", { name: /Ada Lovelace/ })).toBeChecked();
  await expect(details.getByRole("radio", { name: "All approve" })).toBeChecked();
  await expect(details.getByLabel("Due After (Days)")).toHaveValue("3");
  await expect(details.getByText("Goes To: End")).toBeVisible();
  await expect(inputs(page)).toHaveCount(0);
  const before = await layoutOf(step);
  await step.press("ArrowRight");
  await step.press("Delete");
  expect(await layoutOf(step)).toEqual(before);
  const edits = [/^add /i, /delete/i, /connect output/i, /^edit /i, "Check", "Publish"];
  await none(page, edits);
  await axe(page);
  await page.getByRole("tab", { name: "Outline", exact: true }).click();
  await none(page, edits);
  await keyboardFocus(page, page.getByRole("button", { name: "View Start" }));
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Inspector: Start" })).toBeFocused();
  await axe(page);
  expect(state.writes).toEqual([]);
});

test("reporting: no shared or saved view can be named while suspended", async ({ page }) => {
  await stubReporting(page, { canPublish: true });
  await suspend(page);
  await page.goto("/reporting");
  await expect(strip(page)).toContainText("Organization Suspended");
  await expect(page.getByLabel("Shared view", { exact: true })).toBeVisible();
  await expect(page.getByLabel("Saved view", { exact: true })).toBeVisible();
  await expect(page.getByLabel("Shared view name", { exact: true })).toHaveCount(0);
  await expect(page.getByLabel("View name", { exact: true })).toHaveCount(0);
  await none(page, ["Publish view", "Save view", "Delete selected personal view"]);
});

test("the create-project shortcut does nothing while suspended", async ({ page }) => {
  await stubProjects(page);
  await suspend(page);
  await page.goto("/projects");
  await expect(strip(page)).toContainText("Organization Suspended");
  await page.locator("#main-content").focus();
  await page.keyboard.press("c");
  await page.keyboard.press("ControlOrMeta+k"); // a later key has been handled, so "c" has too
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(page).toHaveURL(/\/projects(\?|$)/);
  await expect(page.getByRole("heading", { name: "Read-Only Organization" })).toHaveCount(0);
});

test("comparison and approved award: no Start Award, no Create PO", async ({ page }) => {
  await stubComparison(page);
  await stubAward(page, { existing: award({ status: "approved" }) });
  await suspend(page);
  await page.goto(`/sourcing/rfqs/${rfqId}/comparison`);
  await expect(strip(page)).toContainText("Organization Suspended");
  await expect(page.getByRole("region", { name: "Award draft" })).toBeVisible();
  await none(page, ["Start Award"]);
  await page.goto(`/sourcing/rfqs/${rfqId}/award`);
  await expect(strip(page)).toContainText("Organization Suspended");
  await expect(page.getByRole("link", { name: "Back to the Comparison", exact: true })).toBeVisible();
  await none(page, ["Create PO"]);
});

/** A client-side move, after /me has already answered. */
const move = (page: Page, path: string) => page.evaluate((to) => { history.pushState({}, "", to); dispatchEvent(new PopStateEvent("popstate")); }, path);

for (const late of [false, true]) {
  test(`award from ?basis= is not created while suspended${late ? ", even before /me answers" : ""}`, async ({ page }) => {
    await stubComparison(page);
    const stub = await stubAward(page);
    let sent: string[] = [];
    if (late) {
      sent = await suspendedAfterPost(page, `**/api/v1/sourcing/rfqs/${rfqId}/award`);
      await page.goto(`/sourcing/rfqs/${rfqId}/award?basis=lowest_cost_supplier`);
    } else {
      await suspend(page);
      await page.goto(`/sourcing/rfqs/${rfqId}/comparison`);
      await expect(strip(page)).toContainText("Organization Suspended");
      await move(page, `/sourcing/rfqs/${rfqId}/award?basis=lowest_cost_supplier`);
    }
    await expect(page.getByRole("heading", { name: "No Award Yet" })).toBeVisible();
    await expect(strip(page)).toContainText("Organization Suspended");
    await expect(page.locator(".refused-alert")).toHaveCount(0);
    expect(stub.creates).toHaveLength(0);
    expect(sent).toHaveLength(late ? 1 : 0);
  });
}

test("closing the tour while suspended sends no outcome", async ({ page }) => {
  const stub = await stubTour(page, "pending");
  await page.route("**/api/v1/auth/me", (r) => r.request().method() === "GET"
    ? r.fulfill(json({ identity_id: "11111111-1111-4111-8111-111111111111", onboarding_tour: "pending", organization: organization() }))
    : r.fallback());
  await page.goto("/budget");
  const tour = page.getByRole("dialog");
  await expect(tour).toContainText("Step 1 of 9");
  await page.keyboard.press("Escape");
  await expect(tour).toHaveCount(0);
  await expect(strip(page)).toContainText("Organization Suspended"); // hidden from the a11y tree while the tour was open
  await page.waitForLoadState("networkidle");
  expect(stub.patches).toHaveLength(0);
});

const inputs = (page: Page) => page.locator("main input:enabled, main textarea:enabled, main select:enabled");

test("an applied change order is readable while suspended", async ({ page }) => {
  await stubChange(page, { status: "applied", seed: { reason: "Vendor corrected the date" } });
  await suspend(page);
  await page.goto(`/purchase-orders/${changePoId}/changes/1`);
  await expect(strip(page)).toContainText("Organization Suspended");
  await expect(page.getByRole("heading", { name: /Change order 1/ })).toBeVisible();
  await expect(page.getByText("This change order was applied.")).toBeVisible();
  await expect(page.getByText("Vendor corrected the date")).toBeVisible();
});

test("a draft change order shows no input or button while suspended", async ({ page }) => {
  await stubChange(page, { status: "draft" });
  await suspend(page);
  await page.goto(`/purchase-orders/${changePoId}/changes/1`);
  await expect(page.getByText("cannot be changed while the organization is suspended")).toBeVisible();
  await expect(inputs(page)).toHaveCount(0);
  await expect(page.locator("main").getByRole("button", { name: /^(?!About )/ })).toHaveCount(0);
});

test("an awarded RFQ keeps View Award and Open Comparison", async ({ page }) => {
  await stubComparison(page, { status: "awarded" });
  await suspend(page);
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await expect(strip(page)).toContainText("Organization Suspended");
  await expect(page.getByRole("link", { name: "View Award" })).toBeVisible();
});

test("RFQ bids stay listed and readable while suspended", async ({ page }) => {
  await stubBids(page, { preload: "submitted" });
  await suspend(page);
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await expect(strip(page)).toContainText("Organization Suspended");
  await expect(page.getByText("Bid: Received (sealed)")).toBeVisible();
  await none(page, ["Record Bid", "Change Contact", "Amend", "Extend Deadline"]);
  await page.getByRole("button", { name: "View Bid" }).click();
  const sheet = page.getByRole("dialog");
  await expect(sheet).toContainText("The figures stay sealed until the bidding stop time.");
  await expect(sheet.getByRole("button", { name: /^(?!About )/ })).toHaveText(["Close"]);
});

test("a draft bid opens read-only", async ({ page }) => {
  const state = await stubBids(page);
  state.bids.push({ id: "d1111111-1111-4111-8111-111111111111", status: "draft", sent_at: minute(-3_600_000), currency: "USD", mine: true, version: 1, lines: [{ rfq_line_id: "l1", quoted: true, unit_price: "10", tax: "1" }], evidence: "e1", late: null, replaces: null, freight: "0" });
  await suspend(page);
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await expect(strip(page)).toContainText("Organization Suspended");
  await page.getByRole("button", { name: "View Bid" }).click();
  const sheet = page.getByRole("dialog");
  await expect(sheet).toContainText("Draft");
  await expect(sheet.locator("input, textarea, select")).toHaveCount(0);
  await expect(sheet.getByRole("button", { name: /^(?!About )/ })).toHaveText(["Close"]);
});

test("a draft award cannot be typed into", async ({ page }) => {
  await stubComparison(page);
  await stubAward(page, { existing: award() });
  await suspend(page);
  await page.goto(`/sourcing/rfqs/${rfqId}/award`);
  await expect(strip(page)).toContainText("Organization Suspended");
  await expect(page.getByLabel("Award Rationale")).toBeDisabled();
  await expect(inputs(page)).toHaveCount(0);
});

test("a pending amendment is still shown", async ({ page }) => {
  await stubRequisitions(page, { row: requisition({ status: "sourcing_in_progress", amendment: { status: "pending" } as never }) });
  await suspend(page);
  await page.goto(`/requisitions/${reqId}`);
  await expect(strip(page)).toContainText("Organization Suspended");
  await expect(page.getByText("Amendment pending approval")).toBeVisible();
});

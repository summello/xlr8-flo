import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { stubTags } from "./tags-fixture";

const rfqId = "11111111-1111-4111-8111-111111111111";
const draftId = "22222222-2222-4222-8222-222222222222";
const reqId = "33333333-3333-4333-8333-333333333333";
const vendorId = "44444444-4444-4444-8444-444444444444";
const unitId = "55555555-5555-4555-8555-555555555555";
const NOW = "2026-10-01T00:00:00Z";
const minute = (ms: number) => new Date(Math.floor((Date.now() + ms) / 60_000) * 60_000).toISOString();

type Options = { recused?: boolean; evaluator?: boolean; canEdit?: boolean; bounced?: boolean; refuseServer?: boolean; twoPages?: boolean; status?: string; canApprove?: boolean; award?: boolean; refuse?: "insufficient-budget" | "po_exists"; awardsFail?: boolean; refreshFail?: boolean; start?: "conflict" | "lost" | "hold" };

/** An in-memory stand-in for the sourcing API: one published RFQ and one draft. */
async function stubRfqs(page: Page, { recused = false, evaluator = true, canEdit = true, bounced = false, refuseServer = false, twoPages = false, status = "published", canApprove = false, award = false, refuse, awardsFail = false, refreshFail = false, start }: Options = {}) {
  const state = { failAwards: awardsFail, failRefresh: false, status: award ? "awarded" : status, awardStatus: "approved", deadline: minute(2 * 86_400_000), version: 1, posts: [] as { path: string; key: string | undefined; body: unknown }[], requests: [] as URL[], starts: [] as Record<string, string>[], release: () => {}, loseNext: start === "lost" };
  const detail = () => ({
    id: rfqId, number: "RFQ-0001", title: "Centrifugal pumps", status: state.status, unit_id: unitId, currency: "USD", owner_email: "buyer@example.test", bids_received: 2,
    version: state.version, edit_revision: state.version, created_at: NOW, updated_at: NOW, deadline_at: state.deadline, deadline_tz: "UTC", published_at: NOW,
    lines: [{ id: "a1", line_no: 1, requisition_id: reqId, requisition_number: "REQ-0042", requisition_line_id: "b1", requisition_line_no: 1, requisition_version: 1, quantity: "4.0000", description: "Pump, 3 inch", uom_code: "EA", needed_by: null, currency: "USD", open_qty: "0.0000", specification: null }],
    invitees: [{ vendor_id: vendorId, contact_ids: ["c1"], vendor_snapshot: { trading_name: "Acme Tooling" }, override_reason: null, invited_by_email: "buyer@example.test", invited_at: NOW, eligible: true, reasons: [],
      deliveries: [{ contact_id: "c1", version: 1, state: bounced ? "bounced" : "sent" }], latest_sent_version: 1, not_told_of: state.version > 1 ? [2] : [] }],
    can_edit: canEdit, can_approve: canApprove,
  });
  const row = (id: string, number: string, status: string) => ({ id, number, title: "Centrifugal pumps", status, unit_id: unitId, owner_email: "buyer@example.test", deadline_at: state.deadline, deadline_tz: "UTC", invitee_count: 1, requisition_numbers: ["REQ-0042"], bids_received: 0 });
  await page.route("**/api/v1/**", async route => {
    const req = route.request(), url = new URL(req.url()), path = url.pathname;
    const send = (body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
    if (path === "/api/v1/auth/sessions" || path === "/api/v1/master/currency") return send([]);
    if (path === "/api/v1/auth/me") return send({ identity_id: unitId });
    if (path === "/api/v1/auth/organizations") return send({ items: [], current_org_id: unitId });
    if (path === "/api/v1/sourcing/rfqs") {
      state.requests.push(url);
      const tab = url.searchParams.get("tab") ?? "all";
      const all = [row(rfqId, "RFQ-0001", "published"), row(draftId, "RFQ-0002", "draft")];
      const rows = tab === "drafts" ? all.slice(1) : tab === "open" ? all.slice(0, 1) : tab === "all" ? all : [];
      if (twoPages && tab === "all") {
        const second = url.searchParams.get("cursor") === "second-page";
        return send({ rows: [all[second ? 1 : 0]], next_cursor: second ? null : "second-page", counts: { drafts: 1, open: 1, evaluating: 0, awarded: 0, all: 2 } });
      }
      return send({ rows, next_cursor: null, counts: { drafts: 1, open: 1, evaluating: 0, awarded: 0, all: 2 } });
    }
    if (path === `/api/v1/sourcing/rfqs/${rfqId}`) {
      if (refreshFail && state.failRefresh) { state.failRefresh = false; return send({ detail: "Down." }, 500); }
      return send(detail());
    }
    if (path === `/api/v1/sourcing/rfqs/${rfqId}/bids`) return send([]);
    if (path === `/api/v1/sourcing/rfqs/${rfqId}/evaluation` && recused) return send({ title: "Conflict", status: 409, detail: "You declared a conflict and are recused from this RFQ.", checks: { problem: "recused" } }, 409);
    if (path === `/api/v1/sourcing/rfqs/${rfqId}/evaluation`) return send({ status: "published", scoring_open: false, criteria: [], source: "default", edit_revision: 1, me: evaluator ? { identity_id: unitId, version: 1, declaration: "none", submitted: false } : null, evaluators: canEdit ? [{ identity_id: unitId, display_name: "Eva Evaluator", version: 1, declaration: "conflict", detail: "Owns shares", declared_at: NOW, submitted: false }, { identity_id: reqId, display_name: "Sam Scorer", version: 1, declaration: "clear", detail: null, declared_at: NOW, submitted: true }] : null, evaluator_count: 1, complete: false, vendors: [], scores: [], weighted: null });
    if (path === `/api/v1/sourcing/rfqs/${rfqId}/versions`) return send(Array.from({ length: state.version }, (_, i) => ({ version: i + 1, reason: i ? "Vendors asked" : null, diff: i ? { deadline_at: { was: "2026-10-02", now: "2026-10-09" } } : {}, snapshot: {}, published_by_email: "buyer@example.test", published_at: NOW })));
    if (path === `/api/v1/sourcing/rfqs/${rfqId}/history`) return send([...(state.version > 1 ? [{ action: "rfq.extend", at: NOW, actor_email: "buyer@example.test", reason: "Vendors asked" }] : []), { action: "rfq.publish", at: NOW, actor_email: "buyer@example.test", reason: null }]);
    if (path === `/api/v1/sourcing/rfqs/${rfqId}/extend-deadline` && req.method() === "POST") {
      const body = req.postDataJSON();
      state.posts.push({ path, key: req.headers()["idempotency-key"], body });
      if (refuseServer) return send({ title: "Validation failed", status: 422, detail: "Choose a deadline later than the current one.", errors: [{ field: "deadline_at", message: "The vendors have already been told a later date." }] }, 422);
      state.deadline = body.deadline_at; state.version = 2;
      return send(detail());
    }
    if (path === `/api/v1/sourcing/rfqs/${rfqId}/start-evaluation` && req.method() === "POST") {
      state.starts.push(req.headers());
      if (state.loseNext) { state.loseNext = false; return route.abort(); }
      if (start === "conflict") return send({ title: "Conflict", status: 409, detail: "This RFQ is no longer closed. Reload the page.", checks: { problem: "invalid_transition" } }, 409);
      if (start === "hold") await new Promise<void>(resolve => { state.release = resolve; });
      state.status = "under_evaluation";
      return send(detail());
    }
    if (path === `/api/v1/sourcing/rfqs/${rfqId}/awards`) return state.failAwards ? (state.failAwards = false, send({}, 500)) : send(award ? [{ id: "aw1", number: "AWD-0001", status: state.awardStatus, total: "1200.0000", budget_total: "1200.0000", currency: "USD", rfq_id: rfqId, created_at: NOW, lines: [{ vendor_id: vendorId, line_no: 1, quantity: "4.0000" }] }] : []);
    if (req.method() === "POST" && (path === `/api/v1/sourcing/rfqs/${rfqId}/cancel` || path === `/api/v1/sourcing/rfqs/${rfqId}/award/supersede`)) {
      state.posts.push({ path, key: req.headers()["idempotency-key"], body: req.postDataJSON() });
      if (refuse === "insufficient-budget") return send({ title: "Conflict", status: 409, type: "insufficient-budget", detail: "The main project no longer has the amount this award returned." }, 409);
      if (refuse === "po_exists") return send({ title: "Conflict", status: 409, detail: "A purchase order was created from this award. It stays." }, 409);
      if (refreshFail) state.failRefresh = true;
      if (path.endsWith("/cancel")) state.status = "cancelled"; else { state.status = "under_evaluation"; state.awardStatus = "superseded"; }
      return send(path.endsWith("/cancel") ? detail() : { id: "aw1" });
    }
    return send({ detail: "Not found." }, 404);
  });
  await stubTags(page);
  return state;
}

test("Cancel RFQ: safe button focused, consequence rows from the server, reason required, cancelled RFQ stays readable", async ({ page }) => {
  const state = await stubRfqs(page, { canApprove: true });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  const opener = page.getByRole("button", { name: "Cancel RFQ", exact: true });
  await opener.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", { name: "Cancel RFQ" });
  await expect(page.getByRole("button", { name: "Keep RFQ" })).toBeFocused();
  await expect(dialog).toContainText("1 invitee is told it is cancelled");
  await expect(dialog).toContainText("2 submitted bids are kept on record");
  await expect(dialog).toContainText("reservation is kept");
  await dialog.getByRole("button", { name: "Cancel RFQ" }).click();
  await expect(dialog.getByRole("alert")).toContainText("Give a reason.");
  expect(state.posts).toHaveLength(0);
  await dialog.getByLabel(/^Reason/).fill("Scope withdrawn");
  await dialog.getByRole("button", { name: "Cancel RFQ" }).click();
  await expect(dialog).toHaveCount(0);
  expect(state.posts[0]).toMatchObject({ path: `/api/v1/sourcing/rfqs/${rfqId}/cancel`, body: { reason: "Scope withdrawn" } });
  expect(state.posts[0]!.key).toBeTruthy();
  await expect(page.getByText("This RFQ is closed to bids")).toBeVisible();
  await expect(page.getByRole("button", { name: "Cancel RFQ", exact: true })).toHaveCount(0);
});

test("Cancel RFQ is hidden without rfq.approve", async ({ page }) => {
  await stubRfqs(page);
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await expect(page.getByRole("button", { name: "Extend Deadline" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Cancel RFQ", exact: true })).toHaveCount(0);
});

test("Escape closes the Cancel RFQ dialog, returns focus to its opener and sends nothing", async ({ page }) => {
  const state = await stubRfqs(page, { canApprove: true });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  const opener = page.getByRole("button", { name: "Cancel RFQ", exact: true });
  await opener.click();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(opener).toBeFocused();
  expect(state.posts).toHaveLength(0);
});

for (const refuse of ["insufficient-budget", "po_exists"] as const) {
  test(`Supersede Award: ${refuse} is shown in words and the reason is kept`, async ({ page }) => {
    const state = await stubRfqs(page, { canApprove: true, award: true, refuse });
    await page.goto(`/sourcing/rfqs/${rfqId}`);
    await page.getByRole("button", { name: "Supersede Award", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Supersede Award" });
    await expect(page.getByRole("button", { name: "Keep Award" })).toBeFocused();
    await dialog.getByLabel(/^Reason/).fill("Wrong vendor");
    await dialog.getByRole("button", { name: "Supersede Award" }).click();
    await expect(dialog.getByRole("alert")).toContainText(refuse === "po_exists" ? "purchase order was created" : "no longer has the amount");
    await expect(dialog.getByLabel(/^Reason/)).toHaveValue("Wrong vendor");
    expect(state.posts).toHaveLength(1);
  });
}

test("Supersede Award: consequence rows, success returns the RFQ to evaluation", async ({ page }) => {
  const state = await stubRfqs(page, { canApprove: true, award: true });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("button", { name: "Supersede Award", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Supersede Award" });
  await expect(dialog).toContainText(/AWD-0001 \(1,200.00\s*USD\)/);
  await expect(dialog).toContainText("1 awarded line to 1 vendor");
  await expect(dialog).toContainText("Refused if a purchase order was created");
  await dialog.getByLabel(/^Reason/).fill("Wrong vendor");
  await dialog.getByRole("button", { name: "Supersede Award" }).click();
  await expect(dialog).toHaveCount(0);
  expect(state.posts[0]).toMatchObject({ path: `/api/v1/sourcing/rfqs/${rfqId}/award/supersede`, body: { reason: "Wrong vendor" } });
  await expect(page.getByRole("button", { name: "Supersede Award", exact: true })).toHaveCount(0);
  await expect(page.getByRole("listitem").filter({ hasText: "Under Evaluation" }).first()).toHaveAttribute("aria-current", "step");
});

test("a failed awards read shows an error with a retry, never a silent missing action", async ({ page }) => {
  await stubRfqs(page, { canApprove: true, award: true, awardsFail: true });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await expect(page.getByRole("alert").filter({ hasText: "Loading the award failed" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Supersede Award", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("button", { name: "Supersede Award", exact: true })).toBeVisible();
});

test("Supersede Award: a failed RFQ reload keeps the dialog open and the retry does not post again", async ({ page }) => {
  const state = await stubRfqs(page, { canApprove: true, award: true, refreshFail: true });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("button", { name: "Supersede Award", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Supersede Award" });
  await dialog.getByLabel(/^Reason/).fill("Wrong vendor");
  await dialog.getByRole("button", { name: "Supersede Award" }).click();
  await expect(dialog.getByRole("alert")).toContainText("could not be reloaded");
  await dialog.getByRole("button", { name: "Supersede Award" }).click();
  await expect(dialog).toHaveCount(0);
  expect(state.posts).toHaveLength(1);
  await expect(page.getByRole("button", { name: "Supersede Award", exact: true })).toHaveCount(0);
});

for (const theme of ["light", "dark"] as const) {
  for (const [name, award] of [["Cancel RFQ", false], ["Supersede Award", true]] as const) {
    test(`the ${name} dialog passes axe in ${theme} theme`, async ({ page }) => {
      await page.addInitScript(t => localStorage.setItem("xlr8flo.theme", t), theme);
      await stubRfqs(page, { canApprove: true, award });
      await page.goto(`/sourcing/rfqs/${rfqId}`);
      await page.locator(".app-shell").waitFor();
      await page.getByRole("button", { name, exact: true }).click();
      await expect(page.getByRole("dialog", { name })).toBeVisible();
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    });
  }
}

const FORBIDDEN = ["Start RFQ", "Cancel RFQ", "Open Comparison", "View Award"];

test("tabs and counts, open an RFQ, extend its deadline and see the new version unsent", async ({ page }) => {
  const state = await stubRfqs(page);
  await page.goto("/sourcing/rfqs");
  await expect(page.getByRole("tab", { name: /^Drafts/ })).toContainText("1");
  await expect(page.getByRole("tab", { name: /^All/ })).toContainText("2");
  await expect(page.getByText("1 of 5").first()).toBeVisible();
  await page.getByRole("tab", { name: /^Drafts/ }).click();
  await expect(page.getByRole("link", { name: "RFQ-0001" })).toHaveCount(0);
  await page.getByRole("tab", { name: /^Open/ }).click();
  expect(state.requests.every(u => Number(u.searchParams.get("page_size")) <= 50)).toBe(true);
  await page.getByRole("link", { name: "RFQ-0001" }).click();
  await expect(page.getByRole("heading", { name: /RFQ-0001/ })).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: "Published" }).first()).toHaveAttribute("aria-current", "step");
  await expect(page.getByRole("link", { name: "REQ-0042" }).first()).toBeVisible();
  await page.getByRole("button", { name: "Extend Deadline" }).click();
  await page.getByLabel("New Date").fill("2099-01-01");
  await page.getByRole("button", { name: "Extend Deadline" }).last().click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(state.posts[0]!.key).toBeTruthy();
  await expect(page.getByText("Version 2").first()).toBeVisible();
  await expect(page.getByText("Not yet told of version 2")).toBeVisible();
  await expect(page.getByText("Vendors asked").first()).toBeVisible();
});

test("the Evaluators card shows declarations to an editor and links to the evaluation only for an evaluator", async ({ page }) => {
  await stubRfqs(page);
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await expect(page.getByRole("heading", { name: "Evaluators" })).toBeVisible();
  await expect(page.getByText("1 evaluator (not recused).")).toBeVisible();
  await expect(page.getByText("Eva Evaluator")).toBeVisible();
  await expect(page.getByText("Recused", { exact: true })).toBeVisible();
  await expect(page.getByText("Scores submitted")).toBeVisible();
  await page.getByRole("link", { name: "Open Evaluation" }).click();
  await expect(page).toHaveURL(`/sourcing/rfqs/${rfqId}/evaluation`);
});

test("without rfq.edit the Evaluators card shows the count only, and no link for a non-evaluator", async ({ page }) => {
  await stubRfqs(page, { canEdit: false, evaluator: false });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await expect(page.getByText("1 evaluator (not recused).")).toBeVisible();
  await expect(page.getByText("Eva Evaluator")).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Open Evaluation" })).toHaveCount(0);
});

test("a recused evaluator gets the server's 409 and the card says so, with a way back to the evaluation", async ({ page }) => {
  await stubRfqs(page, { recused: true });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await expect(page.getByRole("heading", { name: "Evaluators" })).toBeVisible();
  await expect(page.getByText("You are recused from this RFQ.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Open Evaluation" })).toBeVisible();
});

test("an awarded RFQ offers View Award, and no other state does", async ({ page }) => {
  await stubRfqs(page, { status: "awarded" });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("link", { name: "View Award" }).click();
  await expect(page).toHaveURL(`/sourcing/rfqs/${rfqId}/award`);
});

test("the shared grid loads the next page with the server's cursor", async ({ page }) => {
  const state = await stubRfqs(page, { twoPages: true });
  await page.goto("/sourcing/rfqs");
  await expect(page.getByRole("link", { name: "RFQ-0001" })).toBeVisible();
  await expect(page.getByRole("link", { name: "RFQ-0002" })).toHaveCount(0);
  await page.getByRole("button", { name: /^Load next/ }).click();
  await expect(page.getByRole("link", { name: "RFQ-0002" })).toBeVisible();
  await expect(page.getByRole("link", { name: "RFQ-0001" })).toBeVisible();
  const cursors = state.requests.map(u => u.searchParams.get("cursor")); // dev strict mode may repeat the first load
  expect(cursors.at(-1)).toBe("second-page");
  expect(cursors.filter(c => c === "second-page")).toHaveLength(1);
  await expect(page.getByRole("button", { name: /^Load next/ })).toHaveCount(0);
});

test("the field refuses an earlier and an equal deadline before anything is sent", async ({ page }) => {
  const state = await stubRfqs(page);
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("button", { name: "Extend Deadline" }).click();
  const submit = page.getByRole("button", { name: "Extend Deadline" }).last();
  await submit.click(); // the dialog opens on the current deadline: equal
  await expect(page.getByRole("alert").filter({ hasText: "later than the current one" })).toBeVisible();
  await expect(page.getByLabel("New Date")).toBeFocused();
  await page.getByLabel("New Date").fill("2020-01-01");
  await submit.click();
  await expect(page.getByRole("alert").filter({ hasText: "later than the current one" })).toBeVisible();
  expect(state.posts).toHaveLength(0);
});

test("a server refusal shows on the field and the input is kept", async ({ page }) => {
  const state = await stubRfqs(page, { refuseServer: true });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("button", { name: "Extend Deadline" }).click();
  await page.getByLabel("New Date").fill("2099-01-01");
  await page.getByLabel(/^Reason/).fill("Vendors asked");
  await page.getByRole("button", { name: "Extend Deadline" }).last().click();
  await expect(page.getByRole("alert").filter({ hasText: "already been told a later date" })).toBeVisible();
  await expect(page.getByLabel("New Date")).toHaveValue("2099-01-01");
  await expect(page.getByLabel(/^Reason/)).toHaveValue("Vendors asked");
  expect(state.posts).toHaveLength(1);
});

test("without rfq.edit there is no Extend Deadline and no Change Contact; with it, a bounce offers Change Contact", async ({ page }) => {
  await stubRfqs(page, { canEdit: false, bounced: true });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await expect(page.getByRole("heading", { name: "Invitees" })).toBeVisible();
  await expect(page.getByText("1 bounced")).toBeVisible();
  await expect(page.getByRole("button", { name: /Extend Deadline|Change Contact/ })).toHaveCount(0);
});

test("a bounce shows Change Contact to someone who can edit", async ({ page }) => {
  await stubRfqs(page, { bounced: true });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await expect(page.getByRole("button", { name: /Change Contact/ })).toBeVisible();
});

test("/sourcing/rfqs shows New RFQ and it lands on the new page", async ({ page }) => {
  await stubRfqs(page);
  await page.goto("/sourcing/rfqs");
  await page.getByRole("link", { name: "New RFQ", exact: true }).click();
  await expect(page).toHaveURL("/sourcing/rfqs/new");
});

test("nothing owned by a later story is in the DOM", async ({ page }) => {
  await stubRfqs(page);
  for (const path of ["/sourcing/rfqs", `/sourcing/rfqs/${rfqId}`]) {
    await page.goto(path);
    await expect(page.locator(".req-page")).toBeVisible();
    for (const name of FORBIDDEN) {
      await expect(page.getByRole("button", { name, exact: true })).toHaveCount(0);
      await expect(page.getByRole("link", { name, exact: true })).toHaveCount(0);
      await expect(page.getByRole("columnheader", { name, exact: true })).toHaveCount(0);
      await expect(page.getByRole("heading", { name, exact: true })).toHaveCount(0);
    }
  }
});

test("keyboard: tabs by arrows, dialog opens on the safe button, Escape returns focus to the opener", async ({ page }) => {
  await stubRfqs(page);
  await page.goto("/sourcing/rfqs");
  await page.getByRole("tab", { name: /^All/ }).focus();
  await page.keyboard.press("Home");
  await expect(page.getByRole("tab", { name: /^Drafts/ })).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("tab", { name: /^Open/ })).toBeFocused();
  await page.keyboard.press("End");
  await expect(page.getByRole("tab", { name: /^All/ })).toBeFocused();
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  const opener = page.getByRole("button", { name: "Extend Deadline" });
  await opener.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "Keep Current Deadline" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(opener).toBeFocused();
});

for (const theme of ["light", "dark"] as const) {
  for (const route of ["/sourcing/rfqs", `/sourcing/rfqs/${rfqId}`]) {
    test(`${route.replace(rfqId, ":id")} passes axe in ${theme} theme`, async ({ page }) => {
      await page.addInitScript(t => localStorage.setItem("xlr8flo.theme", t), theme);
      await stubRfqs(page, { bounced: true });
      await page.goto(route);
      await page.locator(".app-shell").waitFor();
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      await expect(page.getByText(route.endsWith("rfqs") ? "RFQ-0001" : "Acme Tooling").first()).toBeVisible();
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    });
  }
}

const csrf = (page: Page) => page.addInitScript(() => { document.cookie = "flo_csrf=test-csrf; path=/"; });
const tabTo = async (page: Page) => { await page.locator(".vendor-name").evaluate(el => { el.tabIndex = -1; el.focus(); }); for (let i = 0; i < 15 && !(await page.evaluate(() => document.activeElement?.textContent?.includes("Start Evaluation"))); i++) await page.keyboard.press("Tab"); };

const shownCases = [["closed", true, true], ["closed", false, false], ["draft", true, false], ["published", true, false], ["under_evaluation", true, false], ["awarded", true, false], ["cancelled", true, false]] as const;
for (const [status, canEdit, shown] of shownCases) {
  test(`Start Evaluation is ${shown ? "shown" : "absent"} on a ${status} RFQ with can_edit ${canEdit}`, async ({ page }) => {
    await stubRfqs(page, { status, canEdit });
    await page.goto(`/sourcing/rfqs/${rfqId}`);
    await expect(page.getByRole("heading", { name: /RFQ-0001/ })).toBeVisible();
    await expect(page.getByRole("button", { name: "Start Evaluation" })).toHaveCount(shown ? 1 : 0);
  });
}

test("Start Evaluation sits before Open Comparison in RFQ actions", async ({ page }) => {
  await stubRfqs(page, { status: "closed" });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await expect(page.getByRole("button", { name: "Start Evaluation" })).toBeVisible();
  const names = await page.getByRole("group", { name: "RFQ actions" }).locator("> *").allInnerTexts();
  expect(names.map(n => n.trim())).toEqual(["Start Evaluation", "Open Comparison"]);
});

for (const keyName of ["Enter", "Space"]) {
  test(`Start Evaluation by keyboard (${keyName}): one POST with key and CSRF, lands on /evaluation with focus in main`, async ({ page }) => {
    await csrf(page);
    const state = await stubRfqs(page, { status: "closed" });
    await page.goto(`/sourcing/rfqs/${rfqId}`);
    await expect(page.getByRole("heading", { name: /RFQ-0001/ })).toBeVisible();
    await tabTo(page);
    const button = page.getByRole("button", { name: "Start Evaluation" });
    await expect(button).toBeFocused();
    const ring = await button.evaluate(el => { const s = getComputedStyle(el); return { outline: s.outlineStyle, shadow: s.boxShadow }; });
    expect(ring.outline !== "none" || ring.shadow !== "none").toBe(true);
    await page.keyboard.press(keyName === "Space" ? " " : keyName);
    await expect(page).toHaveURL(`/sourcing/rfqs/${rfqId}/evaluation`);
    expect(state.starts).toHaveLength(1);
    expect(state.starts[0]!["idempotency-key"]).toBeTruthy();
    expect(state.starts[0]!["x-csrf-token"]).toBe("test-csrf");
    await expect(page.locator("main")).toBeFocused();
  });
}

test("Start Evaluation by a non-evaluator: the screen says so and Back to the RFQ offers Open Comparison, not Start Evaluation", async ({ page }) => {
  await csrf(page);
  await stubRfqs(page, { status: "closed", evaluator: false });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("button", { name: "Start Evaluation" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("You are not an evaluator on this RFQ")).toBeVisible();
  await page.getByRole("link", { name: "Back to the RFQ" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("link", { name: "Open Comparison" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Start Evaluation" })).toHaveCount(0);
});

test("Start Evaluation pending: label changes, button stays focused and enabled, a second Enter sends nothing", async ({ page }) => {
  await csrf(page);
  const state = await stubRfqs(page, { status: "closed", start: "hold" });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  const button = page.getByRole("button", { name: "Start Evaluation" });
  await button.focus();
  await page.keyboard.press("Enter");
  const busy = page.getByRole("button", { name: "Starting…" });
  await expect(busy).toBeFocused();
  await expect(busy).toHaveAttribute("aria-busy", "true");
  await expect(busy).not.toBeDisabled();
  await page.keyboard.press("Enter");
  await page.waitForTimeout(200);
  expect(state.starts).toHaveLength(1);
  state.release();
  await expect(page).toHaveURL(`/sourcing/rfqs/${rfqId}/evaluation`);
  expect(state.starts).toHaveLength(1);
});

test("Start Evaluation 409: the server's detail shows in the alert, URL and focus stay, a new press uses a new key", async ({ page }) => {
  await csrf(page);
  const state = await stubRfqs(page, { status: "closed", start: "conflict" });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  const button = page.getByRole("button", { name: "Start Evaluation" });
  await button.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("alert").filter({ hasText: "no longer closed" })).toBeVisible();
  await expect(page).toHaveURL(`/sourcing/rfqs/${rfqId}`);
  await expect(button).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("alert").filter({ hasText: "no longer closed" })).toBeVisible();
  expect(state.starts).toHaveLength(2);
  expect(state.starts[1]!["idempotency-key"]).not.toBe(state.starts[0]!["idempotency-key"]);
});

test("Start Evaluation lost response: the alert shows and the retry carries the same key", async ({ page }) => {
  await csrf(page);
  const state = await stubRfqs(page, { status: "closed", start: "lost" });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("button", { name: "Start Evaluation" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("alert").filter({ hasText: "Starting evaluation" })).toBeVisible();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(`/sourcing/rfqs/${rfqId}/evaluation`);
  expect(state.starts).toHaveLength(2);
  expect(state.starts[1]!["idempotency-key"]).toBe(state.starts[0]!["idempotency-key"]);
});

for (const theme of ["light", "dark"] as const) {
  test(`closed RFQ with Start Evaluation passes axe in ${theme} theme, with and without the failure alert`, async ({ page }) => {
    await csrf(page);
    await page.addInitScript(t => localStorage.setItem("xlr8flo.theme", t), theme);
    await stubRfqs(page, { status: "closed", start: "conflict" });
    await page.goto(`/sourcing/rfqs/${rfqId}`);
    await page.locator(".app-shell").waitFor();
    await expect(page.getByRole("button", { name: "Start Evaluation" })).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    await page.getByRole("button", { name: "Start Evaluation" }).click();
    await expect(page.getByRole("alert").filter({ hasText: "no longer closed" })).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

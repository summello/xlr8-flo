import { planLimit, refuse } from "./plan-limit";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { inFlight, refusal, scripted } from "./submit-retry-fixture";

import { HOUR, minute, rfqId, stubBids, type Options } from "./sourcing-bids-fixture";

const stamp = (iso: string) => ({ date: iso.slice(0, 10), time: iso.slice(11, 16) });
async function key(page: Page, sent: { date: string; time: string }, { prices = true }: { prices?: boolean } = {}) {
  await page.getByLabel("Vendor Sent It On (date)").fill(sent.date);
  await page.getByLabel(/^Time \(24-hour/).fill(sent.time);
  await page.getByLabel("Evidence (the vendor's email or file)").setInputFiles({ name: "vendor-email.txt", mimeType: "text/plain", buffer: Buffer.from("quote") });
  if (prices) {
    await page.getByLabel("Unit price, line 1 (USD)").fill("10");
    await page.getByLabel("Tax, line 1 (USD)").fill("5");
    await page.getByLabel("Line 2 not quoted").check();
  }
}

test("record a bid with one Not Quoted line and typed tax, submit it, see it received and counted", async ({ page }) => {
  const state = await stubBids(page);
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await expect(page.getByRole("heading", { name: "Bids", exact: true })).toBeVisible();
  await expect(page.getByText("Bid: No bid yet")).toBeVisible();
  await page.getByRole("button", { name: "Record Bid" }).click();
  await key(page, stamp(minute(-HOUR)));
  await page.getByRole("button", { name: "Save Draft" }).click();
  await expect(page.getByRole("row", { name: /^Total/ })).toContainText("45.00 USD"); // 4 x 10 + 5 tax, from the server
  const patch = state.posts.find(p => p.method === "PATCH")!;
  expect(patch.ifMatch).toMatch(/^"?\d+"?$/);
  expect((patch.body as { lines: unknown[] }).lines).toEqual([{ rfq_line_id: "l1", quoted: true, unit_price: "10", tax: "5" }, { rfq_line_id: "l2", quoted: false }]);
  await page.getByRole("button", { name: "Submit Bid" }).click();
  await expect(page.getByText("Received. The figures stay sealed")).toBeVisible();
  await expect(page.locator("section[aria-labelledby=rfq-card-bids]").getByText("1 bid received.")).toBeVisible(); // the detail count moves at once
  expect(state.posts.every(p => p.method === "PATCH" || p.key)).toBe(true); // every POST carries an Idempotency-Key
  await page.keyboard.press("Escape");
  await expect(page.getByText("Bid: Received (sealed)")).toBeVisible();
  await page.goto("/sourcing/rfqs");
  await expect(page.getByRole("columnheader", { name: "Bids" })).toBeVisible({ timeout: 15_000 }); // the grid mounts after a session call
  await expect(page.getByRole("row", { name: /RFQ-0001/ }).getByRole("cell", { name: "1", exact: true })).toBeVisible();
});

test("E13-S33 keyboard only: Save Draft returns focus to Save Draft, Submit Bid lands on the read-only Status", async ({ page }) => {
  await stubBids(page);
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("button", { name: "Record Bid" }).focus(); await page.keyboard.press("Enter");
  await key(page, stamp(minute(-HOUR)));
  const save = page.getByRole("button", { name: "Save Draft" });
  await save.focus(); await page.keyboard.press("Enter");
  await expect(page.getByRole("row", { name: /^Total/ })).toContainText("45.00 USD");
  await expect(save).toBeFocused();
  await page.getByRole("button", { name: "Submit Bid" }).focus(); await page.keyboard.press("Enter");
  await expect(page.getByText("Received. The figures stay sealed")).toBeVisible();
  const status = page.locator(".bid-readonly [tabindex='-1']");
  await expect(status).toHaveText("Submitted");
  await expect(status).toBeFocused();
});

test("a quoted line with a blank tax cannot be saved and the error names the line", async ({ page }) => {
  const state = await stubBids(page);
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("button", { name: "Record Bid" }).click();
  await key(page, stamp(minute(-HOUR)));
  await page.getByLabel("Tax, line 1 (USD)").fill("");
  await page.getByRole("button", { name: "Save Draft" }).click();
  await expect(page.getByRole("alert").getByText("Enter the tax on this line, or 0 if none.")).toBeVisible();
  await expect(page.getByLabel("Unit price, line 1 (USD)")).toHaveValue("10"); // input kept
  expect(state.posts).toHaveLength(0);
});

test.describe("the vendor's time is read in the RFQ's zone, whatever the browser's", () => {
  test.use({ timezoneId: "America/New_York" });
  test("23:30 in Asia/Kolkata for a 23:59 Asia/Kolkata deadline is on time", async ({ page }) => {
    const state = await stubBids(page, { deadline: "2099-12-01T18:29:00.000Z", tz: "Asia/Kolkata" });
    await page.goto(`/sourcing/rfqs/${rfqId}`);
    await page.getByRole("button", { name: "Record Bid" }).click();
    await key(page, { date: "2099-12-01", time: "23:30" });
    await page.getByRole("button", { name: "Submit Bid" }).click();
    await expect(page.getByText("Received. The figures stay sealed")).toBeVisible();
    expect((state.posts[0]!.body as { sent_at: string }).sent_at).toBe("2099-12-01T18:00:00.000Z");
    await expect(page.getByText("This bid is late")).toHaveCount(0);
  });
});

test("a clock-change gap in the vendor's time is refused in words", async ({ page }) => {
  await stubBids(page, { tz: "Europe/London" });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("button", { name: "Record Bid" }).click();
  await key(page, { date: "2026-03-29", time: "01:30" });
  await page.getByRole("button", { name: "Save Draft" }).click();
  await expect(page.getByText("This time does not exist in Europe/London (the clocks change). Enter the vendor's time again.").first()).toBeVisible();
});

test("late: a buyer is blocked with no accept action, a lead accepts the same draft with a reason", async ({ page, browser }) => {
  const deadline = minute(-2 * HOUR), sent = stamp(minute(-HOUR));
  await stubBids(page, { deadline });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("button", { name: "Record Bid" }).click();
  await key(page, sent);
  await page.getByRole("button", { name: "Submit Bid" }).click();
  await expect(page.getByText("This bid is late.")).toBeVisible();
  await expect(page.getByText("Ask a sourcing lead to open this draft and accept it.")).toBeVisible();
  await expect(page.getByRole("button", { name: /Accept Late Bid/ })).toHaveCount(0);

  const lead = await browser.newPage();
  const state = await stubBids(lead, { lead: true, deadline, preload: "other-late-draft" });
  await lead.goto(`/sourcing/rfqs/${rfqId}`);
  await expect(lead.getByText("Bid: Draft, Late — Waiting for a Lead")).toBeVisible();
  await lead.getByRole("button", { name: "Record Bid" }).click();
  await lead.getByRole("button", { name: "Accept Late Bid and Save" }).click();
  await expect(lead.getByText("Enter a reason of 1 to 500 characters.").first()).toBeVisible();
  await lead.getByLabel("Reason for Accepting a Late Bid").fill("Courier strike");
  await lead.getByRole("button", { name: "Accept Late Bid and Save" }).click();
  await expect(lead.getByText("Late, Accepted By Override").first()).toBeVisible();
  expect(state.posts.at(-1)!.body).toEqual({ accept_late_reason: "Courier strike" });
  expect(state.posts.at(-1)!.ifMatch).toBeTruthy();
  await lead.keyboard.press("Escape");
  await expect(lead.getByText("Bid: Late, Accepted By Override")).toBeVisible();
});

test("lateness is the vendor's sent time, never the keyed time", async ({ page }) => {
  await stubBids(page, { lead: true, deadline: minute(-2 * HOUR), preload: "other-ontime-draft" });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await expect(page.getByText("Bid: Draft", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Record Bid" }).click();
  await expect(page.getByText("This draft was sent on time.")).toBeVisible();
  await expect(page.getByText("This bid is late.")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Accept Late Bid/ })).toHaveCount(0);
});

test("after the deadline the Bids card opens the comparison and a submitted bid shows its whole response", async ({ page }) => {
  await stubBids(page, { lead: true, deadline: minute(-HOUR), preload: "replaced" });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("link", { name: "Open the bid comparison" }).click();
  await expect(page).toHaveURL(`/sourcing/rfqs/${rfqId}/comparison`);
  await expect(page.getByRole("heading", { name: "RFQ-0001 · Centrifugal pumps", level: 2 })).toBeVisible();
  await page.getByRole("link", { name: "Back to the RFQ" }).click();
  await page.getByRole("button", { name: "Record Bid" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("link", { name: "Open the vendor's email or file" })).toHaveAttribute("href", /\/attachments\/e1\/content$/);
  for (const text of ["14 days", "DAP Kuwait", "2 years", "Excludes crating", "ISO 9001 certified", "Not Met", "Certificate pending"]) await expect(dialog.getByText(text).first()).toBeVisible();
});

test("keyboard: follow the replacement chain from the replacement to the original and back", async ({ page }) => {
  await stubBids(page, { lead: true, preload: "replaced" });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("button", { name: "Record Bid" }).click(); // opens the replacement: the current bid
  const back = page.getByRole("button", { name: "Open the original bid" });
  await back.focus();
  await page.keyboard.press("Enter");
  const forward = page.getByRole("button", { name: "Open the replacement bid" });
  await expect(forward).toBeVisible();
  await forward.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "Open the original bid" })).toBeVisible();
});

test("replace needs a reason and a sent time before the deadline; after it the action is gone", async ({ page }) => {
  const state = await stubBids(page, { preload: "submitted" });
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("button", { name: "Record Bid" }).click();
  await page.getByRole("button", { name: "Replace", exact: true }).click();
  await page.getByRole("button", { name: "Replace Bid" }).click();
  await expect(page.getByText("Enter a reason of 1 to 500 characters.")).toBeVisible();
  await page.getByLabel("Vendor Sent It On (date)").fill(stamp(minute(-HOUR)).date);
  await page.getByLabel(/^Time \(24-hour/).fill(stamp(minute(-HOUR)).time);
  await page.getByLabel("Reason for Replacing").fill("Typo in price");
  await page.getByRole("button", { name: "Replace Bid" }).click();
  await expect(page.getByRole("button", { name: "Submit Bid" })).toBeVisible(); // the replacement draft opens for keying
  expect(state.posts.at(-1)!.body).toMatchObject({ reason: "Typo in price" });
  // the replacement opens with the original's currency and the sent time just entered, and the first save carries them
  const sent = stamp(minute(-HOUR));
  await expect(page.getByLabel("Vendor's Currency")).toHaveValue("EUR");
  await expect(page.getByLabel("Vendor Sent It On (date)")).toHaveValue(sent.date);
  await expect(page.getByLabel(/^Time \(24-hour/)).toHaveValue(sent.time);
  await page.getByLabel("Evidence (the vendor's email or file)").setInputFiles({ name: "v.txt", mimeType: "text/plain", buffer: Buffer.from("q") });
  await page.getByLabel("Line 1 not quoted").uncheck(); // a replacement copies structure only: every line starts Not Quoted
  await page.getByLabel("Unit price, line 1 (EUR)").fill("9");
  await page.getByLabel("Tax, line 1 (EUR)").fill("0");
  await page.getByRole("button", { name: "Save Draft" }).click();
  await expect.poll(() => state.posts.some(p => p.method === "PATCH")).toBe(true);
  expect(state.posts.find(p => p.method === "PATCH")!.body).toMatchObject({ currency: "EUR", rfq_version: 1, sent_at: new Date(`${sent.date}T${sent.time}:00Z`).toISOString() });

  const after = await page.context().newPage();
  await stubBids(after, { deadline: minute(-HOUR), preload: "submitted" });
  await after.goto(`/sourcing/rfqs/${rfqId}`);
  await after.getByRole("button", { name: "Record Bid" }).click();
  await expect(after.getByText("Bids can no longer be replaced after the bidding stop time.")).toBeVisible();
  await expect(after.getByRole("button", { name: "Replace", exact: true })).toHaveCount(0);
});

test("keyboard: Record Bid opens the sheet, focus stays inside, Escape returns to Record Bid", async ({ page }) => {
  await stubBids(page);
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  const opener = page.getByRole("button", { name: "Record Bid" });
  await opener.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  for (let i = 0; i < 40; i++) {
    await page.keyboard.press("Tab");
    expect(await dialog.evaluate(d => d.contains(document.activeElement))).toBe(true);
  }
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(opener).toBeFocused();
});

for (const theme of ["light", "dark"] as const) {
  test(`the bid sheet passes axe in ${theme} theme`, async ({ page }) => {
    await page.addInitScript(t => localStorage.setItem("xlr8flo.theme", t), theme);
    await stubBids(page);
    await page.goto(`/sourcing/rfqs/${rfqId}`);
    await page.getByRole("button", { name: "Record Bid" }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

const BID_SUBMIT = /\/bids\/[^/]+\/submit$/;
const patches = (state: { posts: { method: string }[] }) => state.posts.filter(p => p.method === "PATCH").length;
const submitBid = (page: Page) => page.getByRole("button", { name: "Submit Bid" }).click();

async function openKeyed(page: Page, steps: Parameters<typeof scripted>[2], options: Options = {}) {
  const state = await stubBids(page, options);
  const keys = await scripted(page, BID_SUBMIT, steps);
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("button", { name: "Record Bid" }).click();
  await key(page, stamp(minute(-HOUR)));
  return { state, keys };
}

test("retry after a lost submit response replays the same key without saving again", async ({ page }) => {
  const { state, keys } = await openKeyed(page, ["abort"]);
  await submitBid(page);
  await expect(page.getByRole("alert").filter({ hasText: /Submitting the bid failed/ })).toBeVisible();
  expect(patches(state)).toBe(1);
  await submitBid(page);
  await expect(page.getByText("Received. The figures stay sealed")).toBeVisible();
  expect(patches(state)).toBe(1);
  expect(keys).toHaveLength(2);
  expect(keys[1]).toBe(keys[0]);
});

test("editing, a new evidence file, or a new late reason after a lost response is a new operation", async ({ page }) => {
  const { state, keys } = await openKeyed(page, ["abort", "abort", "pass"]);
  await submitBid(page);
  await expect(page.getByRole("alert").filter({ hasText: /Submitting the bid/ })).toBeVisible();
  await page.getByLabel("Freight (USD)").fill("3");
  await submitBid(page);
  await expect(page.getByRole("alert").filter({ hasText: /Submitting the bid/ })).toBeVisible();
  expect(patches(state)).toBe(2);
  expect(keys[1]).not.toBe(keys[0]);
  await page.getByLabel("Evidence (the vendor's email or file)").setInputFiles({ name: "other.txt", mimeType: "text/plain", buffer: Buffer.from("other") });
  await submitBid(page);
  await expect(page.getByText("Received. The figures stay sealed")).toBeVisible();
  expect(patches(state)).toBe(3);
  expect(state.posts.filter(p => p.body === "file")).toHaveLength(2);
  expect(keys[2]).not.toBe(keys[1]);
});

test("a changed late-acceptance reason after a lost response is a new operation", async ({ page }) => {
  const late = stamp(minute(-HOUR));
  const state = await stubBids(page, { lead: true, deadline: minute(-2 * HOUR) });
  const keys = await scripted(page, BID_SUBMIT, ["pass", "abort", "abort", "pass"]);
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("button", { name: "Record Bid" }).click();
  await key(page, late);
  await submitBid(page); // late: the stub asks for a reason
  await page.getByLabel("Reason for Accepting a Late Bid").fill("Courier strike");
  const accept = page.getByRole("button", { name: "Accept Late Bid and Save" });
  await accept.click();
  await expect(page.getByRole("alert").filter({ hasText: /Submitting the bid/ })).toBeVisible();
  const saved = patches(state);
  await accept.click(); // same reason: replay, no save
  await expect(page.getByRole("alert").filter({ hasText: /Submitting the bid/ })).toBeVisible();
  expect(patches(state)).toBe(saved);
  expect(keys[2]).toBe(keys[1]);
  await page.getByLabel("Reason for Accepting a Late Bid").fill("Courier strike, confirmed");
  await accept.click();
  await expect(page.locator("dd", { hasText: "Late, Accepted By Override" })).toBeVisible();
  expect(patches(state)).toBe(saved + 1);
  expect(keys[3]).not.toBe(keys[2]);
});

test("a definitive refusal drops the key; a request_in_flight conflict keeps it", async ({ page }) => {
  const { state, keys } = await openKeyed(page, [refusal, inFlight]);
  await submitBid(page);
  await expect(page.getByRole("alert").filter({ hasText: /Refused\./ })).toBeVisible();
  await submitBid(page); // refused for good: a new operation
  await expect(page.getByText(/still being processed/)).toBeVisible();
  expect(keys[1]).not.toBe(keys[0]);
  expect(patches(state)).toBe(2);
  await submitBid(page); // in flight: same key, no save
  await expect(page.getByText("Received. The figures stay sealed")).toBeVisible();
  expect(keys[2]).toBe(keys[1]);
  expect(patches(state)).toBe(2);
});

test("a replacement evidence file with the same name and size is still a new operation", async ({ page }) => {
  const { state, keys } = await openKeyed(page, ["abort"]);
  await submitBid(page);
  await expect(page.getByRole("alert").filter({ hasText: /Submitting the bid failed/ })).toBeVisible();
  expect(patches(state)).toBe(1);
  await page.getByLabel("Evidence (the vendor's email or file)").setInputFiles({ name: "vendor-email.txt", mimeType: "text/plain", buffer: Buffer.from("QUOTE") }); // "quote" before: same name, same size
  await submitBid(page);
  await expect(page.getByText("Received. The figures stay sealed")).toBeVisible();
  expect(patches(state)).toBe(2);
  expect(state.posts.filter(p => p.body === "file")).toHaveLength(2);
  expect(keys[1]).not.toBe(keys[0]);
});

test("E18-S04: bid evidence over the storage limit shows the server's words and keeps the entry", async ({ page }) => {
  await openKeyed(page, ["pass"]);
  await page.route("**/attachments", route => route.request().method() === "POST" ? refuse(route, "storage") : route.fallback());
  await submitBid(page);
  await expect(page.locator("#bid-evidence-error")).toContainText(planLimit("storage"));
  await expect(page.getByLabel("Unit price, line 1 (USD)")).toHaveValue("10");
});

test("E18-S13: evidence uploaded before a refused save is still linked by the next save, without a second upload", async ({ page }) => {
  const { state } = await openKeyed(page, ["pass"]);
  let refused = false;
  await page.route(/\/bids\/[^/]+$/, route => {
    if (route.request().method() !== "PATCH" || refused) return route.fallback();
    refused = true;
    return route.fulfill({ status: 422, contentType: "application/problem+json", body: JSON.stringify({ title: "Validation failed", status: 422, detail: "Refused once.", correlation_id: "ref-bid" }) });
  });
  const save = page.getByRole("button", { name: "Save Draft" });
  await save.click();
  await expect(page.getByRole("alert").filter({ hasText: "Refused once." }).first()).toBeVisible();
  await save.click();
  await expect.poll(() => patches(state)).toBe(1);
  expect(state.posts.filter(p => p.body === "file")).toHaveLength(1);
  expect(state.posts.find(p => p.method === "PATCH")!.body).toMatchObject({ evidence_attachment_id: "evidence-1" });
});

test("E18-S14: retyping the currency of a saved draft keeps the sheet open and the saved totals in their own currency", async ({ page }) => {
  await stubBids(page);
  await page.goto(`/sourcing/rfqs/${rfqId}`);
  await page.getByRole("button", { name: "Record Bid" }).click();
  await key(page, stamp(minute(-HOUR)));
  await page.getByRole("button", { name: "Save Draft" }).click();
  const total = page.getByRole("row", { name: /^Total/ });
  await expect(total).toContainText("45.00 USD");
  const currency = page.locator("#bid-currency");
  await currency.fill("US"); // as one Backspace leaves it
  await expect(currency).toHaveValue("US");
  await expect(total).toContainText("45.00 USD");
  await currency.fill("EUR");
  await expect(total).toContainText("45.00 USD");
});

test("E30-S13: the evidence opens only once it passed its scan", async ({ page }) => {
  await stubBids(page, { deadline: minute(-HOUR), preload: "submitted" });
  let scan = "pending";
  await page.route("**/api/v1/documents/bid/*/attachments", (route) => scan === "" ? route.fulfill({ status: 500, contentType: "application/problem+json", body: '{"correlation_id":"scan-1"}' })
    : route.fulfill({ json: [{ id: "e1", scan_status: scan }] }));
  const open = async () => { await page.goto(`/sourcing/rfqs/${rfqId}`); await page.getByRole("button", { name: "Record Bid" }).click(); };
  const link = page.getByRole("link", { name: "Open the vendor's email or file" });
  await open();
  await expect(page.getByRole("dialog")).toContainText("Scanning. It is still being checked.");
  await expect(link).toHaveCount(0);
  scan = "quarantined"; await open();
  await expect(page.getByRole("dialog")).toContainText("Quarantined. It was quarantined by the scan and cannot be opened.");
  await expect(link).toHaveCount(0);
  scan = ""; await open();
  const alert = page.getByRole("dialog").getByRole("alert");
  await expect(alert).toContainText("The file could not be checked.");
  await expect(alert).toContainText("scan-1");
  scan = "clean"; await alert.getByRole("button", { name: "Try Again" }).click();
  await expect(link).toHaveAttribute("href", "/api/v1/attachments/e1/content");
});

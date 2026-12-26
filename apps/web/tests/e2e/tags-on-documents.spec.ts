import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { keyboardFocus } from "./helpers";
import { stubPo, poId } from "./po-screens-fixture";
import { stubEditor, poId as editorPoId } from "./po-editor-fixture";
import { projectId, stubProjects } from "./projects-fixture";
import { amendmentRead, justificationChange, stubChanges } from "./requisition-changes-fixture";
import { instanceId, lineRow, reqId, requisition, reservation, stubRequisitions } from "./requisitions-fixture";
import { rfqId, stubBids } from "./sourcing-bids-fixture";
import { stubTags, tagGroup } from "./tags-fixture";
import { stubVendors, vendorId } from "./vendors-fixture";

const XSS = "<img src=x onerror=alert(1)>";
const LONG = "A".repeat(60);
const risk = tagGroup(1, "Risk Tier", [["High", "rose"], ["Low", "green"], ["Legacy", "slate", true]], { required: true });
const region = tagGroup(2, "Region", [["North", "blue"], ["South", "teal"], ["East", "lime"], [LONG, "gold"], [XSS, "amber"]], { selection: "multi" });
const chosen = () => [
  { ...risk, chosen: [risk.tags[0]!.id] },
  { ...region, chosen: region.tags.map(t => t.id) },
];

const SCREENS: [string, string, (page: Page) => Promise<unknown>][] = [
  ["project", `/projects/${projectId}`, page => stubProjects(page)],
  ["requisition", `/requisitions/${reqId}`, page => stubRequisitions(page, { row: requisition() })],
  ["vendor", `/vendors/${vendorId}`, page => stubVendors(page)],
  ["rfq", `/sourcing/rfqs/${rfqId}`, page => stubBids(page)],
  ["purchase order", `/purchase-orders/${poId}`, page => stubPo(page)],
];

const card = (page: Page) => page.getByRole("region", { name: "Tags", exact: true });
const sheet = (page: Page) => page.getByRole("dialog", { name: "Edit Tags" });
// .command-trigger has no accessible name below 768px: a shell defect outside this story.
const axe = async (page: Page) => expect((await new AxeBuilder({ page }).exclude(".command-trigger").analyze()).violations).toEqual([]);

async function openProject(page: Page, options: Parameters<typeof stubTags>[1] = { groups: chosen() }) {
  await stubProjects(page);
  const tags = await stubTags(page, options);
  await page.goto(`/projects/${projectId}`);
  return tags;
}

for (const [name, url, stub] of SCREENS) {
  for (const theme of ["light", "dark"] as const) {
    for (const width of [1280, 375]) {
      test(`${name}: strip, card and sheet, ${theme} at ${width}`, async ({ page }) => {
        await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
        await page.setViewportSize({ width, height: 900 });
        await stub(page);
        await stubTags(page, { groups: chosen() });
        await page.goto(url);
        const strip = page.locator(".tag-list").first();
        await expect(strip.locator(":scope > li > .tag")).toHaveCount(3);
        await expect(strip).toContainText("Risk Tier: High");
        const more = strip.getByRole("button", { name: /more tags/ });
        await more.focus();
        await expect(page.locator(".tag-more-popover:popover-open")).toContainText("Region: ");
        await page.keyboard.press("Escape");
        await expect(card(page)).toContainText("Choose one · Required");
        await expect(card(page)).toContainText("Choose any");
        await axe(page);
        await card(page).getByRole("button", { name: "Edit Tags" }).click();
        await expect(sheet(page).getByRole("radio", { name: "High" })).toBeFocused();
        await expect(sheet(page).getByRole("checkbox", { name: "North" })).toBeVisible();
        await axe(page);
        // the 60-character and markup names are text and do not widen the page or the sheet
        expect(await page.locator("img[src=x]").count()).toBe(0);
        await expect(sheet(page)).toContainText(XSS);
        expect(await sheet(page).evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      });
    }
  }
}

test("nothing chosen or nothing readable draws no strip; a hidden group is absent", async ({ page }) => {
  await openProject(page, { groups: [risk] });
  await expect(card(page)).toContainText("Risk Tier");
  await expect(card(page)).toContainText("None chosen");
  await expect(card(page)).toContainText("Required: choose one");
  await expect(card(page)).not.toContainText("Region");
  await expect(page.locator(".tag-list")).toHaveCount(0);
});

test("save sends changed groups only, updates card and strip, returns focus and announces", async ({ page }) => {
  const tags = await openProject(page);
  const edit = card(page).getByRole("button", { name: "Edit Tags" });
  await edit.click();
  await sheet(page).getByRole("radio", { name: "Low" }).check();
  await sheet(page).getByRole("button", { name: "Save Tags" }).click();
  await expect(sheet(page)).toBeHidden();
  expect(tags.puts).toEqual([{ [risk.id]: [risk.tags[1]!.id] }]);
  await expect(edit).toBeFocused();
  await expect(card(page)).toContainText("Tags saved.");
  await expect(card(page)).toContainText("Low");
  await expect(page.locator(".tag-list").first()).toContainText("Risk Tier: Low");
});

test("keyboard only: open, change, save; Escape discards and returns focus", async ({ page }) => {
  const tags = await openProject(page);
  const edit = card(page).getByRole("button", { name: "Edit Tags" });
  await expect(edit).toBeVisible();
  await keyboardFocus(page, edit);
  await page.keyboard.press("Enter");
  await expect(sheet(page).getByRole("radio", { name: "High" })).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await expect(sheet(page).getByRole("radio", { name: "Low" })).toBeChecked();
  await page.keyboard.press("Escape");
  await expect(sheet(page)).toBeHidden();
  await expect(edit).toBeFocused();
  expect(tags.puts).toEqual([]);
  await page.keyboard.press("Enter");
  await expect(sheet(page).getByRole("radio", { name: "High" })).toBeChecked();
  await page.keyboard.press("ArrowDown");
  await keyboardFocus(page, sheet(page).getByRole("button", { name: "Save Tags" }));
  await page.keyboard.press("Enter");
  await expect(edit).toBeFocused();
  expect(tags.puts).toHaveLength(1);
});

test("after submission: banner, no clear control, the last required tag is locked, a 422 lands on its group", async ({ page }) => {
  const last = tagGroup(3, "Site", [["Plant 4", "violet"], ["Plant 5", "indigo"]], { selection: "multi", required: true });
  const tags = await openProject(page, { final: true, groups: [{ ...risk, chosen: [risk.tags[0]!.id] }, { ...last, chosen: [last.tags[0]!.id] }] });
  await card(page).getByRole("button", { name: "Edit Tags" }).click();
  await expect(sheet(page)).toContainText("You can change a required tag but not clear it.");
  await expect(sheet(page).getByRole("radio", { name: "None" })).toHaveCount(0);
  await expect(sheet(page).getByRole("checkbox", { name: /Plant 4/ })).toBeDisabled();
  await expect(sheet(page)).toContainText("Required: keep at least one");
  tags.writeStatus = 422;
  tags.writeBody = { errors: [{ field: `tags.${risk.id}`, message: `Group ${risk.id} takes one tag.` }] };
  await sheet(page).getByRole("radio", { name: "Low" }).check();
  await sheet(page).getByRole("button", { name: "Save Tags" }).click();
  await expect(sheet(page).getByRole("group", { name: /Risk Tier/ })).toContainText("Group Risk Tier takes one tag.");
  await expect(sheet(page).getByRole("alert")).toContainText("Group Risk Tier takes one tag.");
  await expect(sheet(page).getByRole("radio", { name: "Low" })).toBeChecked();
});

test("a retired applied tag is dashed, worded and removable; one not applied is not offered", async ({ page }) => {
  const legacy = risk.tags[2]!;
  // the server lists a retired tag only when it is applied
  const applied = { ...risk, required: false, chosen: [legacy.id] };
  const tags = await openProject(page, { groups: [applied] });
  await expect(card(page).locator(".tag-retired")).toContainText("Retired");
  await card(page).getByRole("button", { name: "Edit Tags" }).click();
  await expect(sheet(page).getByRole("radio", { name: /Legacy.*Retired/ })).toBeChecked();
  await sheet(page).getByRole("radio", { name: "None" }).check();
  await sheet(page).getByRole("button", { name: "Save Tags" }).click();
  await expect(sheet(page)).toBeHidden();
  expect(tags.puts).toEqual([{ [risk.id]: [] }]);
});

test("view only: no Edit Tags, says why", async ({ page }) => {
  await openProject(page, { can_edit: false, groups: chosen().map(g => ({ ...g, editable: false })) });
  await expect(card(page)).toContainText("You can view these tags but not change them.");
  await expect(card(page).getByRole("button", { name: "Edit Tags" })).toHaveCount(0);
  await axe(page);
});

test("save failure keeps the choice; tag_forbidden refetches and the sheet stays", async ({ page }) => {
  const tags = await openProject(page);
  await card(page).getByRole("button", { name: "Edit Tags" }).click();
  await sheet(page).getByRole("radio", { name: "Low" }).check();
  const save = sheet(page).getByRole("button", { name: "Save Tags" });
  const failed = "Tags could not be saved. Nothing was changed. Your choices are still here. Try again.";
  tags.writeStatus = 500;
  await save.click();
  await expect(sheet(page).getByRole("alert")).toContainText(failed);
  await expect(sheet(page).getByRole("radio", { name: "Low" })).toBeChecked();
  tags.writeStatus = 403;
  tags.writeBody = { checks: { problem: "tag_forbidden" } };
  tags.options = { ...tags.options, can_edit: false, groups: tags.options.groups.map(g => ({ ...g, editable: false })) };
  await save.click();
  // The open sheet hides the page behind it from the accessibility tree.
  await expect(page.getByRole("region", { name: "Tags", exact: true, includeHidden: true })).toContainText("You can view these tags but not change them.");
  await expect(sheet(page).getByRole("alert")).toContainText(failed);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("heading", { name: "Tags", exact: true })).toBeFocused();
});

test("loading, load error with Try Again, and no groups", async ({ page }) => {
  await stubProjects(page);
  const tags = await stubTags(page);
  tags.readStatus = 503;
  await page.goto(`/projects/${projectId}`);
  await expect(card(page).getByRole("alert")).toContainText("Tags could not be loaded. Nothing was changed. Try again.");
  await expect(card(page)).toContainText("ref-tags");
  let release = () => {};
  const held = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/api/v1/documents/*/*/tags/options", async route => { await held; await route.fulfill({ json: tags.options }); });
  await card(page).getByRole("button", { name: "Try Again" }).click();
  await expect(card(page).getByRole("status", { name: "Loading tags" })).toBeVisible();
  release();
  await expect(card(page)).toContainText("No tag groups are set up for projects.");
});

const REFUSAL = {
  type: "about:blank", title: "Validation failed", status: 422, correlation_id: "ref-req", checks: { problem: "required_tags_missing" },
  errors: [{ field: `tags.${risk.id}`, message: "Choose a Risk Tier." }, { field: "tags", message: "A required label you cannot see is missing. Ask an administrator." }],
};

async function expectRefusal(page: Page, noun: string) {
  const summary = page.getByRole("alert", { name: `This ${noun} cannot be submitted yet.` });
  await expect(summary).toBeFocused();
  await expect(summary.getByRole("listitem")).toHaveText(["Choose a Risk Tier.", "A required label you cannot see is missing. Ask an administrator."]);
  await expect(card(page)).toContainText("Required: choose one");
  await summary.getByRole("link", { name: "Choose a Risk Tier." }).click();
  await expect(card(page).getByRole("button", { name: "Edit Tags" })).toBeFocused();
}

test("project submit refused lists the missing groups and leads to the card", async ({ page }) => {
  await openProject(page, { groups: [risk] });
  await page.route(`**/api/v1/projects/${projectId}/transitions`, route => route.fulfill({ status: 422, contentType: "application/problem+json", body: JSON.stringify(REFUSAL) }));
  await page.getByRole("button", { name: "Approval pending" }).click();
  await expectRefusal(page, "project");
});

test("purchase order submit refused shows the summary on the editor", async ({ page }) => {
  await stubEditor(page);
  await stubTags(page, { groups: [risk] });
  await page.route(`**/api/v1/purchase-orders/${editorPoId}/submit`, route => route.fulfill({ status: 422, contentType: "application/problem+json", body: JSON.stringify(REFUSAL) }));
  await page.goto(`/purchase-orders/${editorPoId}/edit`);
  await page.getByRole("button", { name: "Submit for Approval" }).click();
  await expectRefusal(page, "purchase order");
});

// E18-S13 P9: both review screens carry the card, so the missing tag can be chosen there and the send repeated.
for (const [kind, url, sent] of [
  ["resubmit", `/requisitions/${reqId}/resubmit`, "Resubmitted as Version 2"],
  ["amendment", `/requisitions/${reqId}/amend/review`, "Applied. The requisition is now Version 2"],
] as const) {
  test(`${kind} refused for a missing tag is put right on the same screen by keyboard`, async ({ page }) => {
    const resubmit = kind === "resubmit";
    await stubChanges(page, {
      row: requisition({ status: resubmit ? "draft" : "sourcing_in_progress", estimate: "20.0000", reservation: reservation("20.0000"), approval: { instance_id: instanceId, status: resubmit ? "returned" : "approved" }, version: 3 }),
      lines: [lineRow(1)], changes: resubmit ? justificationChange : { ...justificationChange, to: "amendment", routing: "not_applicable" }, amendment: resubmit ? null : amendmentRead(),
    });
    const tags = await stubTags(page, { groups: [risk] });
    await page.route(/\/api\/v1\/requisitions\/[^/]+\/(transitions|amendments\/\d+\/submit)$/, route =>
      route.request().method() === "POST" && !tags.options.groups[0]!.chosen.length
        ? route.fulfill({ status: 422, contentType: "application/problem+json", body: JSON.stringify(REFUSAL) }) : route.fallback());
    await page.goto(url);
    const send = page.locator(".req-action-bar .form-submit");
    await keyboardFocus(page, send);
    await page.keyboard.press("Enter");
    const summary = page.getByRole("alert", { name: "This requisition cannot be submitted yet." });
    await expect(summary).toBeFocused();
    await expect(summary).toContainText("ref-req");
    await axe(page);
    await keyboardFocus(page, summary.getByRole("link", { name: "Choose a Risk Tier." }));
    await page.keyboard.press("Enter");
    await expect(card(page).getByRole("button", { name: "Edit Tags" })).toBeFocused();
    await page.keyboard.press("Enter");
    await sheet(page).getByRole("radio", { name: "High" }).focus();
    await page.keyboard.press("Space");
    await keyboardFocus(page, sheet(page).getByRole("button", { name: "Save Tags" }));
    await page.keyboard.press("Enter");
    await expect(card(page)).toContainText("Tags saved.");
    await keyboardFocus(page, send);
    await page.keyboard.press("Enter");
    await expect(page.getByRole("status").filter({ hasText: sent })).toBeFocused();
  });
}

test("while tags are saving nothing in the sheet can change; a failed refresh keeps what was saved", async ({ page }) => {
  const tags = await openProject(page);
  let release = () => {};
  const held = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/api/v1/documents/*/*/tags", async route => { await held; await route.fallback(); });
  await card(page).getByRole("button", { name: "Edit Tags" }).click();
  await sheet(page).getByRole("radio", { name: "Low" }).check();
  await sheet(page).getByRole("button", { name: "Save Tags" }).click();
  await expect(sheet(page).getByRole("button", { name: "Saving…" })).toBeDisabled();
  await expect(sheet(page).getByRole("radio", { name: "High" })).toBeDisabled();
  await expect(sheet(page).getByRole("checkbox", { name: "North" })).toBeDisabled();
  tags.readStatus = 500;
  release();
  await expect(sheet(page)).toBeHidden();
  const alert = card(page).getByRole("alert");
  await expect(alert).toContainText("Tags could not be refreshed. These are the last ones loaded.");
  await expect(alert).toContainText("ref-tags");
  await expect(card(page)).toContainText("Low");
  await expect(card(page)).not.toContainText("High");
  await axe(page);
  tags.readStatus = 0;
  await alert.getByRole("button", { name: "Try Again" }).click();
  await expect(alert).toHaveCount(0);
  await expect(card(page)).toContainText("Low");
});

test("E18-S14: access that ends while the sheet is open removes the tags and closes it", async ({ page }) => {
  const tags = await openProject(page);
  await card(page).getByRole("button", { name: "Edit Tags" }).click();
  await sheet(page).getByRole("radio", { name: "Low" }).check();
  tags.writeStatus = 403;
  tags.writeBody = { checks: { problem: "tag_forbidden" } };
  tags.readStatus = 403;
  await sheet(page).getByRole("button", { name: "Save Tags" }).click();
  await expect(sheet(page)).toBeHidden();
  await expect(card(page).getByRole("alert")).toContainText("Tags could not be loaded.");
  await expect(card(page)).not.toContainText("Risk Tier");
  await expect(card(page).getByRole("button", { name: "Edit Tags" })).toHaveCount(0);
});

test("E30-S13: refused tags stay forgotten when the next try fails for another reason", async ({ page }) => {
  const tags = await openProject(page);
  await card(page).getByRole("button", { name: "Edit Tags" }).click();
  await sheet(page).getByRole("radio", { name: "Low" }).check();
  tags.writeStatus = 403;
  tags.writeBody = { checks: { problem: "tag_forbidden" } };
  tags.readStatus = 403;
  await sheet(page).getByRole("button", { name: "Save Tags" }).click();
  await expect(sheet(page)).toBeHidden();
  tags.readStatus = 500;
  const again = page.waitForResponse((response) => response.url().includes("/tags/options") && response.status() === 500);
  await card(page).getByRole("alert").getByRole("button", { name: "Try Again" }).click();
  await again;
  await expect(card(page).getByRole("alert")).toContainText("Tags could not be loaded.");
  await expect(card(page)).not.toContainText("Risk Tier");
  await expect(sheet(page)).toBeHidden();
});

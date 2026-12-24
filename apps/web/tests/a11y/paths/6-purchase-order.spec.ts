import { expect, test } from "@playwright/test";
import { awardId, stubPoCreate } from "../../e2e/po-create-fixture";
import { poId as editorPoId, stubEditor } from "../../e2e/po-editor-fixture";
import { stubIssue } from "../../e2e/po-issue-fixture";
import { poId } from "../../e2e/po-screens-fixture";
import { activate, announce, axe, focusOk, press, reducedMotionSame, reflow, tabTo, THEMES, typeInto, useTheme } from "./helpers";

test.setTimeout(180_000); // Many keyboard steps, each with an axe pass in a theme: well past the 30 s CI default.

// Path 6: create, submit and issue a purchase order. Keyboard only; the API is mocked and serves each next state.
test.use({ viewport: { width: 1400, height: 1000 } });

for (const theme of THEMES) {
  test(`path 6 create, submit and issue a PO by keyboard only (${theme})`, async ({ page, baseURL }) => {
    await useTheme(page, theme);
    await page.context().addCookies([{ name: "flo_csrf", value: "test-csrf", url: baseURL ?? "http://localhost" }]);

    // Create the draft POs from an award.
    await stubPoCreate(page, { boltEligible: false, canOverride: true });
    await page.goto(`/purchase-orders/new?award=${awardId}`);
    await expect(page.getByRole("heading", { name: "Acme Tooling" })).toBeVisible();
    await axe(page, "create PO form");
    await reflow(page);
    await reducedMotionSame(page, page.getByRole("button", { name: "Create Draft POs" }));
    await tabTo(page, page.getByLabel("Override Reason"));
    await page.keyboard.type("Only stockist");
    await announce(page, () => activate(page, page.getByRole("button", { name: "Create Draft POs" })), /Created PO-0001/);
    await expect(page.getByRole("status", { name: "Created purchase orders" })).toBeFocused();
    await axe(page, "draft POs created");

    // Edit and submit the draft.
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await stubEditor(page);
    await page.goto(`/purchase-orders/${editorPoId}/edit`);
    await expect(page.getByRole("heading", { name: "PO-0007" })).toBeVisible();
    await axe(page, "PO editor");
    await typeInto(page, page.getByLabel("Tax, line 2"), "39");
    await announce(page, () => activate(page, page.getByRole("button", { name: "Submit for Approval" })), /^Purchase Order$/);
    await focusOk(page, "after submit");
    // The submitted state, not just the address (screen-reader script, path 6 step 4).
    await expect(page.getByRole("region", { name: "Purchase order detail" }).getByText("Approval pending", { exact: false }).first()).toBeVisible();
    await expect(page.getByRole("alert").filter({ hasText: /not found|does not exist/i })).toHaveCount(0);
    await axe(page, "PO submitted");

    // Issue it.
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await page.emulateMedia({ reducedMotion: "reduce" });
    await stubIssue(page, { sequence: [["queued"]] });
    await page.goto(`/purchase-orders/${poId}`);
    await page.getByRole("heading", { name: "PO-0007", level: 2 }).waitFor();
    await activate(page, page.getByRole("button", { name: "Issue", exact: true }));
    await expect(page.getByRole("button", { name: "Not Yet" })).toBeFocused();
    await axe(page, "issue dialog");
    await press(page, "Tab");
    await expect(page.getByRole("dialog").getByRole("button", { name: "Issue", exact: true })).toBeFocused();
    await announce(page, () => press(page, "Enter"), "Purchase Order Issued");
    await expect(page.getByRole("heading", { name: "Result" })).toBeVisible({ timeout: 20_000 });
    await axe(page, "PO issued");
  });
}

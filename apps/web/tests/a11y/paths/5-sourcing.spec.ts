import { expect, test } from "@playwright/test";
import { stubAward } from "../../e2e/award-fixture";
import { HOUR, minute, rfqId, stubBids } from "../../e2e/sourcing-bids-fixture";
import { activate, announce, axe, focusOk, press, reducedMotionSame, reflow, tabTo, THEMES, useTheme } from "./helpers";

// Many keyboard steps, each with an axe pass in a theme: well past the 30 s CI default.
test.setTimeout(180_000);

// Path 5: RFQ -> bid -> award. The RFQ is the published one the buyer opens; the API is mocked and serves each next state
// (the rfq-close job has no screen). The one non-keyboard step: the OS file dialog, so the evidence input is reached
// by Tab, shown to have a programmatic label, and then given its file with setInputFiles.
test.use({ viewport: { width: 1600, height: 1000 } });

for (const theme of THEMES) {
  test(`path 5 RFQ, bid and award by keyboard only (${theme})`, async ({ page }) => {
    await useTheme(page, theme);
    await stubBids(page);
    await page.goto(`/sourcing/rfqs/${rfqId}`);
    await expect(page.getByRole("heading", { name: "Bids", exact: true })).toBeVisible();
    await axe(page, "RFQ detail");
    await reflow(page);
    await reducedMotionSame(page, page.getByRole("button", { name: "Record Bid" }));

    await activate(page, page.getByRole("button", { name: "Record Bid" }));
    const sent = minute(-HOUR);
    const date = page.getByLabel("Vendor Sent It On (date)");
    await tabTo(page, date);
    await date.fill(sent.slice(0, 10)); // a date input is typed by segment; fill sets it as the browser does
    const time = page.getByLabel(/^Time \(24-hour/);
    await tabTo(page, time);
    await time.fill(sent.slice(11, 16));
    const evidence = page.getByLabel("Evidence (the vendor's email or file)");
    await tabTo(page, evidence);
    await evidence.setInputFiles({ name: "vendor-email.txt", mimeType: "text/plain", buffer: Buffer.from("quote") });
    await tabTo(page, page.getByLabel("Unit price, line 1 (USD)"));
    await page.keyboard.type("10");
    await tabTo(page, page.getByLabel("Tax, line 1 (USD)"));
    await page.keyboard.type("5");
    await tabTo(page, page.getByLabel("Line 2 not quoted"));
    await press(page, "Space");
    await axe(page, "bid sheet");
    await announce(page, () => activate(page, page.getByRole("button", { name: "Save Draft" })), "Draft saved.");
    await expect(page.getByRole("row", { name: /^Total/ })).toContainText("45.00 USD");
    await announce(page, () => activate(page, page.getByRole("button", { name: "Submit Bid" })), "Received");
    await expect(page.getByText("Received. The figures stay sealed")).toBeVisible();
    await axe(page, "bid received");

    await page.unrouteAll({ behavior: "ignoreErrors" });
    await stubAward(page);
    await page.goto(`/sourcing/rfqs/${rfqId}/comparison`);
    await expect(page.getByRole("button", { name: "Start Award" })).toBeVisible();
    await axe(page, "comparison");
    await announce(page, () => activate(page, page.getByRole("button", { name: "Start Award" })), /^Award$/);
    await expect(page.getByRole("heading", { name: "Award AWD-0001" })).toBeVisible();
    await activate(page, page.getByRole("button", { name: "Set All to Lowest" }));
    await tabTo(page, page.getByLabel(/Award Rationale/));
    await page.keyboard.type("Best value across both lines");
    await axe(page, "award draft");
    await announce(page, () => activate(page, page.getByRole("button", { name: "Submit for Approval" })), /Approval Pending/);
    await expect(page.getByText(/Approval Pending/)).toBeVisible();
    await focusOk(page, "after award submit");
    await axe(page, "award pending");
  });
}

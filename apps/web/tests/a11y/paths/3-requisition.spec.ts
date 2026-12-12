import { expect, test } from "@playwright/test";
import { stubRequisitions } from "../../e2e/requisitions-fixture";
import { activate, announce, axe, focusOk, reducedMotionSame, reflow, tabTo, THEMES, useTheme } from "./helpers";

// Many keyboard steps, each with an axe pass in a theme: well past the 30 s CI default.
test.setTimeout(180_000);

// Path 3: create a requisition and submit it. Keyboard only; the API is mocked.
for (const theme of THEMES) {
  test(`path 3 create a requisition and submit it by keyboard only (${theme})`, async ({ page }) => {
    await useTheme(page, theme);
    await stubRequisitions(page);
    await page.goto("/requisitions/new");
    await page.locator("#req-title").waitFor();
    await axe(page, "new requisition");
    await reflow(page);
    await reducedMotionSame(page, page.locator("#req-title"));

    const type = async (selector: string, text: string) => { await tabTo(page, page.locator(selector)); await page.keyboard.type(text); };
    await type("#req-title", "Press brake");
    await type("#req-project_id", "PRJ-0001");
    await type("#req-department_code", "D");
    await type("#req-ledger_account_code", "L");
    await tabTo(page, page.locator("#req-needed_by"));
    await page.locator("#req-needed_by").fill("2030-01-31"); // a date input is typed by segment; fill sets it as the browser does
    await type("#req-delivery_address_id", "North");
    await type("#req-justification", "End of life");

    await activate(page, page.getByRole("button", { name: "Add item line" }));
    await focusOk(page, "after adding a line");
    await tabTo(page, page.getByLabel("Description, line 1"));
    await page.keyboard.type("Part");
    await type('[aria-label="Quantity, line 1"]', "2");
    await type('[aria-label="Unit, line 1"]', "ea");
    await type('[aria-label="Unit price, line 1"]', "9");
    await axe(page, "requisition with a line");

    // The sticky action bar must not hide the control the keyboard just reached (2.4.11).
    await announce(page, () => activate(page, page.getByRole("button", { name: "Submit for approval" })), /Reserved .* against/);
    await expect(page.getByRole("heading", { name: /Submitted for Approval/ })).toBeVisible();
    await axe(page, "requisition submitted");
    await announce(page, () => activate(page, page.getByRole("link", { name: "View requisition" })), /Press brake/);
    await expect(page.getByRole("button", { name: "Withdraw requisition" })).toBeVisible();
    await axe(page, "requisition detail");
  });
}

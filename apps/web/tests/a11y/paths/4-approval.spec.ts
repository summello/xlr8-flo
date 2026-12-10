import { expect, test } from "@playwright/test";
import { stubApprovals } from "../../e2e/approvals-fixture";
import { activate, announce, axe, press, reducedMotionSame, reflow, tabTo, THEMES, typeInto, useTheme } from "./helpers";

// Many keyboard steps, each with an axe pass in a theme: well past the 30 s CI default.
test.setTimeout(180_000);

// Path 4: approve from the inbox. A budget-change request arrives here as a task (the budget screen is read-only),
// so this is its decision path too. Keyboard only; the API is mocked.
for (const theme of THEMES) {
  test(`path 4 approve from the inbox by keyboard only (${theme})`, async ({ page }) => {
    await useTheme(page, theme);
    const state = await stubApprovals(page);
    await page.goto("/approvals?tab=pending");
    await page.locator(".appr-table tbody tr").first().waitFor();
    await axe(page, "approval inbox");
    await reflow(page);
    await reducedMotionSame(page, page.getByRole("tab", { name: /Pending/ }));

    const tabs = page.getByRole("tab", { name: /Pending/ });
    await tabTo(page, tabs);
    await press(page, "ArrowRight");
    await press(page, "ArrowLeft");
    // Opening the sheet is a context change: focus moves into a named dialog, which is what a screen reader announces (not a status message).
    await activate(page, page.getByRole("button", { name: /REQ-00401/ }));
    await expect(page.getByRole("dialog")).toHaveAccessibleName(/\S/);
    await expect(page.getByRole("button", { name: "Close", exact: true }).first()).toBeFocused();
    await expect(page.getByText("Why It Reached You")).toBeVisible();
    await axe(page, "decision panel");

    await typeInto(page, page.getByLabel(/Comment or Reason/), "Approved with thanks");
    await announce(page, () => activate(page, page.getByRole("button", { name: "Approve" })), "Recorded: you");
    await expect(page.getByRole("button", { name: "Back to Inbox" })).toBeFocused();
    // A11Y-007: the outcome is a live region, not only text.
    await expect(page.getByRole("status")).toContainText("Recorded: you");
    expect(state.posts[0]?.body).toMatchObject({ outcome: "approve", comment: "Approved with thanks" });
    await axe(page, "decision recorded");
    await press(page, "Tab");
    await expect(page.getByRole("button", { name: /^Next: REQ-00402/ })).toBeFocused();
  });
}

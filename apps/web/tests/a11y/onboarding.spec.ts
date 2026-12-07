import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

import { stubTour } from "../e2e/onboarding-fixture";

test.setTimeout(90_000);

for (const theme of ["light", "dark"] as const) {
  test(`the tour passes axe on step 1 and the terms step in ${theme} theme`, async ({ page }) => {
    await page.addInitScript((selected) => { localStorage.setItem("xlr8flo.theme", selected); }, theme);
    await stubTour(page, "pending");
    await page.goto("/budget");
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    const dialog = page.getByRole("dialog");
    await expect(dialog).toContainText("Step 1 of 9");
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    await dialog.locator(".tour-next").click();
    await expect(dialog).toContainText("Five words on every budget");
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

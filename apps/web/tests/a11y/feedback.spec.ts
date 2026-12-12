import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

import { stubPreferences } from "../e2e/preferences-fixture";

for (const theme of ["light", "dark"] as const) {
  test(`feedback dialog passes axe in ${theme} theme`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("xlr8flo.theme", t), theme);
    await stubPreferences(page, { me: { theme } });
    await page.goto("/settings/preferences");
    await page.locator(".app-shell").waitFor();
    await page.getByText("Account menu").click();
    await page.getByRole("button", { name: "Send Feedback" }).click();
    const dialog = page.getByRole("dialog", { name: "Send Feedback" });
    await dialog.getByRole("button", { name: "Send" }).click();
    await expect(dialog.getByRole("alert")).toBeVisible();
    const results = await new AxeBuilder({ page }).analyze();
    expect(results.violations).toEqual([]);
  });

  test(`the not-found state passes axe in ${theme} theme`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("xlr8flo.theme", t), theme);
    await stubPreferences(page, { me: { theme } });
    await page.goto("/no-such-page");
    await page.locator(".app-shell").waitFor();
    await expect(page.getByRole("heading", { name: "We could not find that page" })).toBeVisible();
    const results = await new AxeBuilder({ page }).analyze();
    expect(results.violations).toEqual([]);
  });
}

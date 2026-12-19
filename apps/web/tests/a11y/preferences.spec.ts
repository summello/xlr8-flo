import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

import { stubPreferences } from "../e2e/preferences-fixture";

for (const theme of ["light", "dark"] as const) {
  test(`/settings/preferences passes axe in ${theme} theme`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("xlr8flo.theme", t), theme);
    await stubPreferences(page, { me: { theme } });
    await page.goto("/settings/preferences");
    await page.locator(".app-shell").waitFor();
    await expect(page.getByRole("heading", { level: 2, name: "Display" })).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    const results = await new AxeBuilder({ page }).analyze();
    expect(results.violations).toEqual([]);
  });
}

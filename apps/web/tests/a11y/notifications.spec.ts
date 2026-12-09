import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

import { notification, stubNotifications } from "../e2e/notifications-fixture";

const items = [notification(1, false), notification(2, true)];

for (const theme of ["light", "dark"] as const) {
  for (const surface of ["panel", "page"] as const) {
    test(`notifications ${surface} passes axe in ${theme} theme`, async ({ page }) => {
      await page.addInitScript((t) => localStorage.setItem("xlr8flo.theme", t), theme);
      await stubNotifications(page, items, 1);
      await page.goto(surface === "page" ? "/notifications" : "/organization");
      await page.locator(".app-shell").waitFor();
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      if (surface === "panel") {
        await page.getByRole("button", { name: /^Notifications/ }).click();
        await expect(page.getByRole("region", { name: "Notifications" }).getByRole("link", { name: /Approval requested 1/ })).toBeVisible();
      } else await expect(page.getByText("Approval requested 1")).toBeVisible();
      const results = await new AxeBuilder({ page }).analyze();
      expect(results.violations).toEqual([]);
    });
  }
}

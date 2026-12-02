import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { stubApprovals } from "../e2e/approvals-fixture";
import { stubDashboard } from "../e2e/dashboard-fixture";
import { projectId } from "../e2e/projects-fixture";
import { reqId, stubRequisitions } from "../e2e/requisitions-fixture";

const routes: [string, (page: Page) => Promise<unknown>][] = [
  [`/projects/${projectId}/dashboard`, stubDashboard],
  ["/requisitions", stubRequisitions],
  [`/requisitions/${reqId}`, stubRequisitions],
  ["/approvals", stubApprovals],
];

for (const theme of ["light", "dark"] as const) {
  for (const [route, stub] of routes) {
    test(`${route} passes axe with a help bubble open in ${theme} theme`, async ({ page }) => {
      await page.addInitScript((selectedTheme) => { localStorage.setItem("xlr8flo.theme", selectedTheme); }, theme);
      await stub(page);
      await page.goto(route);
      await page.locator(".app-shell").waitFor();
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      await page.locator(".help-tip").first().click();
      await expect(page.locator(".help-bubble").getByRole("status")).toBeVisible();
      const results = await new AxeBuilder({ page }).analyze();
      expect(results.violations).toEqual([]);
    });
  }
}

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { bearer, stubInvitation } from "./invitation-fixture";
import { stubApprovals } from "../e2e/approvals-fixture";
import { stubDashboard } from "../e2e/dashboard-fixture";
import { poId, stubPo } from "../e2e/po-screens-fixture";
import { projectId } from "../e2e/projects-fixture";
import { stubReporting } from "../e2e/reporting-fixture";
import { stubVendors, vendorId } from "../e2e/vendors-fixture";
import { reqId, requisition, stubRequisitions } from "../e2e/requisitions-fixture";

async function stubReq(page: Page) {
  const state = await stubRequisitions(page, { row: requisition() });
  state.list = [requisition()];
}

const routes: [string, (page: Page) => Promise<unknown>][] = [
  [`/projects/${projectId}/dashboard`, stubDashboard],
  ["/requisitions", stubReq],
  ["/reporting", stubReporting],
  [`/requisitions/${reqId}`, stubReq],
  ["/approvals", stubApprovals],
  [`/purchase-orders/${poId}`, stubPo],
  [`/vendors/${vendorId}`, stubVendors],
  [`/invite/${bearer}`, stubInvitation],
];

test.setTimeout(90_000);

for (const theme of ["light", "dark"] as const) {
  for (const [route, stub] of routes) {
    test(`${route} passes axe with a help bubble open in ${theme} theme`, async ({ page }) => {
      await page.addInitScript((selectedTheme) => { localStorage.setItem("xlr8flo.theme", selectedTheme); }, theme);
      await stub(page);
      await page.goto(route);
      await page.locator(route.startsWith("/invite/") ? ".auth-root" : ".app-shell").waitFor();
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      await page.waitForLoadState("networkidle");
      if (route === "/approvals") await page.getByRole("button", { name: /REQ-00401/ }).first().click();
      await page.locator(".help-tip").first().click();
      await expect(page.locator(".help-bubble").getByRole("status")).toBeVisible();
      const results = await new AxeBuilder({ page }).analyze();
      expect(results.violations).toEqual([]);
    });
  }
}

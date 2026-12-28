import { expect, test } from "@playwright/test";

import { stubTrial } from "../e2e/trial-fixture";

// Screens no suite ends on. Only playwright.review.config.ts runs these.
test("sign-up, check your email", async ({ page }) => {
  await stubTrial(page);
  await page.goto("/sign-up");
  await page.locator("#full_name").fill("Ada Fixture");
  await page.locator("#company").fill("Fixture Capital");
  await page.locator("#email").fill("ada@example.test");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Check Your Email", level: 1 })).toBeFocused();
});

test("sign-up, company", async ({ page }) => {
  await stubTrial(page);
  await page.goto("/sign-up/company");
  await expect(page.getByRole("heading", { name: "Name Your Company", level: 1 })).toBeVisible();
});

test("sourcing, with one RFQ", async ({ page }) => {
  const id = "11111111-1111-4111-8111-111111111111";
  const row = { id, number: "RFQ-0001", title: "Centrifugal pumps", status: "published", unit_id: id, owner_email: "buyer@example.test", deadline_at: "2030-01-01T00:00:00Z", deadline_tz: "UTC", invitee_count: 1, requisition_numbers: ["REQ-0042"], bids_received: 0 };
  const answers: Record<string, unknown> = {
    "/auth/sessions": [], "/master/currency": [], "/auth/me": { identity_id: id }, "/auth/organizations": { items: [], current_org_id: id },
    "/sourcing/rfqs": { rows: [row], next_cursor: null, counts: { drafts: 0, open: 1, evaluating: 0, awarded: 0, all: 1 } },
  };
  await page.route("**/api/v1/**", (route) => {
    const answer = answers[new URL(route.request().url()).pathname.replace("/api/v1", "")];
    return route.fulfill({ status: answer ? 200 : 404, contentType: "application/json", body: JSON.stringify(answer ?? {}) });
  });
  await page.goto("/sourcing");
  await expect(page.getByText("RFQ-0001")).toBeVisible();
});

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

/** A signed-in shell whose `/me` lists the given modules as switched off (E20-S04, SUP-004). */
async function stubMe(page: Page, disabled: string[]) {
  await page.route("**/api/v1/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    const org = "11111111-1111-4111-8111-111111111111";
    if (path === "/api/v1/auth/me") {
      return route.fulfill({ json: { identity_id: org, onboarding_tour: "dismissed", organization: { id: org, demo: false, disabled_features: disabled } } });
    }
    if (path === "/api/v1/auth/organizations") return route.fulfill({ json: { items: [], current_org_id: org } });
    if (path === "/api/v1/auth/sessions") return route.fulfill({ json: [] });
    return route.fulfill({ status: 404, contentType: "application/problem+json", body: "{}" });
  });
}

const notFound = (page: Page) => page.getByRole("heading", { name: "We could not find that page" });
const sidebar = (page: Page) => page.getByRole("complementary", { name: "Primary sidebar" });

test("assets off: no navigation, no command, not-found pages, axe and keyboard", async ({ page }) => {
  await stubMe(page, ["assets"]);
  await page.goto("/assets");
  await expect(notFound(page)).toBeVisible();
  await expect(sidebar(page).getByRole("link", { name: "Purchase orders" })).toBeVisible();
  await expect(sidebar(page).getByRole("link", { name: "Assets" })).toHaveCount(0);
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

  // the sidebar stays keyboard-navigable: the last link follows the one before it
  await sidebar(page).getByRole("link", { name: "Sourcing" }).focus();
  await page.keyboard.press("Tab");
  await expect(sidebar(page).getByRole("link", { name: "Purchase orders" })).toBeFocused();

  await page.keyboard.press("Control+k");
  const dialog = page.getByRole("dialog", { name: "Command menu" });
  await expect(dialog.getByRole("option", { name: "Go to Purchase orders" })).toBeVisible();
  await expect(dialog.getByRole("option", { name: "Go to Assets" })).toHaveCount(0);

  await expect(page).toHaveTitle("Page Not Found");

  await page.goto("/assets/123");
  await expect(notFound(page)).toBeVisible();
  await expect(page).toHaveTitle("Page Not Found");
});

test("assets off: no mobile navigation item", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await stubMe(page, ["assets"]);
  await page.goto("/assets");
  await page.getByRole("button", { name: /navigation/i }).click();
  const drawer = page.getByRole("dialog", { name: "Navigation" });
  await expect(drawer.getByRole("link", { name: "Purchase orders" })).toBeVisible();
  await expect(drawer.getByRole("link", { name: "Assets" })).toHaveCount(0);
});

test("assets on: navigation, command and page as before", async ({ page }) => {
  await stubMe(page, []);
  await page.goto("/assets");
  await expect(sidebar(page).getByRole("link", { name: "Assets" })).toBeVisible();
  await expect(page.getByRole("heading", { level: 1, name: "Assets" })).toBeVisible();
  await expect(notFound(page)).toHaveCount(0);
  await page.keyboard.press("Control+k");
  await expect(page.getByRole("option", { name: "Go to Assets" })).toBeVisible();
});

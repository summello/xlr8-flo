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

test("E30-S13: a gated address says nothing about itself until the settings are known", async ({ page }) => {
  const titles: string[] = [];
  await page.exposeFunction("sawTitle", (title: string) => titles.push(title));
  await page.addInitScript(() => {
    const report = () => void (window as unknown as { sawTitle: (title: string) => void }).sawTitle(document.title);
    new MutationObserver(report).observe(document, { subtree: true, childList: true, characterData: true });
  });
  await stubMe(page, ["assets"]);
  let answer: () => void = () => {};
  const held = new Promise<void>((resolve) => { answer = resolve; });
  await page.route("**/api/v1/auth/me", async (route) => { await held; await route.fallback(); });
  await page.goto("/assets");
  await expect(page.getByRole("heading", { level: 1, name: "Loading" })).toBeVisible();
  await expect(page).toHaveTitle("XLR8 FLO");
  await expect(page.getByText("Asset screens arrive")).toHaveCount(0);
  await expect(sidebar(page).getByRole("link", { name: "Purchase orders" })).toBeVisible();
  await expect(sidebar(page).getByRole("link", { name: "Assets" })).toHaveCount(0);
  answer();
  await expect(notFound(page)).toBeVisible();
  await expect(page).toHaveTitle("Page Not Found");
  expect(titles.filter((title) => title.includes("Assets"))).toEqual([]);
});

for (const firstAnswer of ["before", "after"] as const) {
  test(`E30-S13: signing out forgets the settings, first answer ${firstAnswer} sign-out`, async ({ page }) => {
    await stubMe(page, []);
    let signedOut = false;
    await page.route("**/api/v1/auth/logout", (route) => { signedOut = left = true; return route.fulfill({ status: 204 }); });
    await page.route("**/api/v1/auth/sessions", (route) => signedOut ? route.fulfill({ status: 401, contentType: "application/problem+json", body: "{}" }) : route.fallback());
    const gates = [0, 1].map(() => { let open = () => {}; const opened = new Promise<void>((resolve) => { open = resolve; }); return { open, opened }; });
    const [first, second] = gates as [(typeof gates)[0], (typeof gates)[0]];
    let shells = 0;
    let left = false;
    await page.route("**/api/v1/auth/me", async (route) => {
      if (left) shells += 1;
      await (left ? second : first).opened;
      await route.fallback();
    });
    await page.goto("/assets");
    await expect(page.getByRole("heading", { level: 1, name: "Loading" })).toBeVisible();
    if (firstAnswer === "before") {
      first.open();
      await expect(page.getByRole("heading", { level: 1, name: "Assets" })).toBeVisible();
    }
    await page.getByText("Account menu", { exact: true }).click();
    await page.getByRole("button", { name: "Sign out", exact: true }).click();
    await expect(page).toHaveURL(/\/sign-in$/);
    await expect(page.getByLabel("Email")).toBeVisible();
    signedOut = false; // the next person signs in on the same page
    await page.goBack();
    await expect.poll(() => shells).toBeGreaterThan(0);
    const late = page.waitForResponse((response) => response.url().endsWith("/api/v1/auth/me")).catch(() => null);
    first.open();
    if (firstAnswer === "after") await late;
    await expect(page.getByRole("heading", { level: 1, name: "Loading" })).toBeVisible();
    await page.waitForTimeout(300); // absence: a late answer would have shown the page by now
    await expect(page.getByRole("heading", { level: 1, name: "Loading" })).toBeVisible();
    await expect(page).not.toHaveTitle("Assets");
    second.open();
    await expect(page.getByRole("heading", { level: 1, name: "Assets" })).toBeVisible();
  });
}

test("E30-S13: when the settings cannot be read a gated address offers a retry and names nothing", async ({ page }) => {
  await stubMe(page, []);
  let fail = true;
  await page.route("**/api/v1/auth/me", (route) => fail ? route.fulfill({ status: 500, contentType: "application/problem+json", body: "{}" }) : route.fallback());
  await page.goto("/assets");
  const alert = page.getByRole("alert").filter({ hasText: "This page could not be loaded." });
  await expect(alert).toBeVisible();
  await expect(page.getByRole("heading", { level: 1, name: "Page Not Loaded" })).toBeVisible();
  await expect(page).toHaveTitle("XLR8 FLO");
  await expect(page.getByRole("heading", { name: "Assets" })).toHaveCount(0);
  await expect(sidebar(page).getByRole("link", { name: "Assets" })).toHaveCount(0);
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  fail = false;
  await alert.getByRole("button", { name: "Try Again" }).press("Enter");
  await expect(page.getByRole("heading", { level: 1, name: "Assets" })).toBeVisible();
  await expect(page).toHaveTitle("Assets");
});

test("E30-S13: the operator address is not named to anyone it refuses", async ({ page }) => {
  await stubMe(page, []);
  const named = /graduation|operator|tenant|limit/i;
  let status = 404, answer: () => void = () => {};
  const held = new Promise<void>((resolve) => { answer = resolve; });
  await page.route("**/api/v1/operator/graduation", async (route) => { await held; await route.fulfill({ status, contentType: "application/problem+json", body: "{}" }); });
  await page.goto("/operator/graduation");
  await expect(page.getByRole("heading", { level: 1, name: "Loading" })).toBeVisible();
  await expect(page.locator("body")).not.toContainText(named);
  await expect(page).toHaveTitle("XLR8 FLO");
  answer();
  await expect(notFound(page)).toBeVisible();
  await expect(page).toHaveTitle("Page Not Found");
  status = 500;
  await page.reload();
  await expect(page.getByRole("alert").first()).toBeVisible();
  await expect(page.locator("body")).not.toContainText(named);
  await expect(page).toHaveTitle("XLR8 FLO");
});

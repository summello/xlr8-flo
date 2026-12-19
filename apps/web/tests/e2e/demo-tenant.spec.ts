import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { keyboardFocus } from "./helpers";
import { stubPreferences } from "./preferences-fixture";

const ORG = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const demoMe = { organization: { id: ORG, demo: true } };
const realMe = { organization: { id: ORG, demo: false } };
const strip = (page: Page) => page.getByRole("region", { name: "Organization status" });

test("the strip stays in view after scrolling, has nothing to focus and is not live", async ({ page }) => {
  for (const viewport of [{ width: 1440, height: 800 }, { width: 375, height: 700 }]) {
    await page.setViewportSize(viewport);
    await stubPreferences(page, { me: demoMe });
    await page.goto("/settings/preferences");
    await expect(strip(page)).toBeVisible();
    await page.locator("#main-content").evaluate((main) => {
      const spacer = document.createElement("div");
      spacer.style.height = "300vh";
      main.append(spacer);
    });
    await page.mouse.wheel(0, 4000);
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(500);
    await expect(strip(page)).toBeInViewport({ ratio: 1 });
    await expect(page.getByRole("banner", { name: "Application header" })).toBeInViewport({ ratio: 1 });
  }
  // The region itself as well as its descendants: tabindex on the strip is the likely regression.
  expect(await strip(page).evaluate((node) => {
    const focusable = "a,button,input,select,textarea,[tabindex],summary";
    return node.matches(focusable) || node.querySelector(focusable) !== null;
  })).toBe(false);
  await expect(strip(page).locator("[aria-live],[role=status],[role=alert]")).toHaveCount(0);
  await expect(strip(page)).not.toHaveAttribute("aria-live", /.*/);
  await expect(strip(page).locator("svg")).toHaveCount(1);
  await expect(strip(page)).toContainText("Demo Organization");
  await expect(strip(page)).toContainText("Sample data, not for real purchasing.");
});

test("the sentence wraps and nothing truncates at every width", async ({ page }) => {
  await stubPreferences(page, { me: demoMe });
  await page.goto("/settings/preferences");
  for (const width of [1920, 1440, 1024, 768, 375]) {
    await page.setViewportSize({ width, height: 800 });
    await expect(strip(page)).toBeVisible();
    for (const part of [strip(page), strip(page).locator("p"), strip(page).locator("strong")]) {
      expect(await part.evaluate((node) => node.scrollWidth <= node.clientWidth + 1 && getComputedStyle(node).textOverflow !== "ellipsis")).toBe(true);
    }
  }
});

test("a demo tenant's tab titles start with Demo, on each page", async ({ page }) => {
  await stubPreferences(page, { me: demoMe });
  for (const path of ["/settings/preferences", "/purchase-orders", "/projects"]) {
    await page.goto(path);
    await expect(page).toHaveTitle(/^Demo · /);
  }
});

test("a real tenant never shows the strip or the prefix, whatever the URL says", async ({ page }) => {
  await stubPreferences(page, { me: realMe });
  await page.addInitScript(() => localStorage.setItem("demo", "true"));
  await page.goto("/settings/preferences?demo=1");
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await page.waitForLoadState("networkidle");
  await expect(strip(page)).toHaveCount(0);
  await expect(page).not.toHaveTitle(/Demo/);
});

test("the chooser marks the demo row in words and an icon, reachable by keyboard", async ({ page }) => {
  await page.route("**/api/v1/auth/sessions", (route) =>
    route.fulfill({ status: 403, headers: { "WWW-Authenticate": "org-select" }, json: { type: "/organization-selection-required", status: 403 } }),
  );
  await page.route("**/api/v1/auth/organizations", (route) =>
    route.fulfill({
      json: {
        current_org_id: null,
        items: [
          { org_id: ORG, name: "Real Co", tenant_label: null, last_used_at: null, demo: false },
          { org_id: ORG.replace("a", "b"), name: "Demo Organization Co", tenant_label: null, last_used_at: null, demo: true },
        ],
      },
    }),
  );
  await page.goto("/sign-in/organization");
  const buttons = page.getByRole("group", { name: "Your organizations" }).getByRole("button");
  await expect(buttons).toHaveCount(2);
  await expect(buttons.first()).not.toContainText(/Demo/);
  await keyboardFocus(page, buttons.nth(1));
  await expect(buttons.nth(1)).toHaveAccessibleName(/Demo Organization Co.*Demo/);
  await expect(buttons.nth(1).locator("svg")).toHaveCount(1);
  // XFN-008: the help bubble sits outside the row buttons.
  await page.getByRole("button", { name: "About Demo Organization" }).click();
  await expect(page.locator(".help-bubble").getByRole("status")).toContainText("not for real purchasing");
});

for (const theme of ["light", "dark"]) {
  test(`axe with the strip shown, ${theme}`, async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await stubPreferences(page, { me: { ...demoMe, theme } });
    await page.goto("/settings/preferences");
    await expect(strip(page)).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    const results = await new AxeBuilder({ page }).include(".tenant-strip").analyze();
    expect(results.violations).toEqual([]);
  });
}

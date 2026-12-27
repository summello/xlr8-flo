import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

async function openCommandMenu(page: Page) {
  await page.keyboard.press("Control+k");
  return page.getByRole("dialog", { name: "Command menu" });
}

test("skip link is first, keyboard-visible, and jumps to main", async ({ page }) => {
  // E15-S14: "/" is now Home with its own controls; this needs a page with nothing focusable in main.
  await page.goto("/organization");
  await page.locator(".app-shell").waitFor();
  // E13-S33: the shell focuses main on arrival; restart keyboard navigation from the top of the document.
  await expect(page.getByRole("main")).toBeFocused();
  await page.evaluate(() => { (document.activeElement as HTMLElement).blur(); window.getSelection()?.collapse(document.body, 0); });
  await page.keyboard.press("Tab");

  const skipLink = page.getByRole("link", { name: "Skip to main content" });
  await expect(skipLink).toBeFocused();
  await expect.poll(() => skipLink.evaluate((link) => getComputedStyle(link).outlineStyle)).not.toBe("none");

  await page.keyboard.press("Enter");
  await expect(page.getByRole("main")).toBeFocused();
});

test("command menu is interactive within one frame and has no open animation", async ({ page }) => {
  await page.goto("/");
  await page.locator(".app-shell").waitFor();
  await page.keyboard.press("Control+k");

  const state = await page.evaluate(
    () =>
      new Promise<{ activeLabel: string | null; animationCount: number; dialogVisible: boolean }>((resolve) => {
        requestAnimationFrame(() => {
          const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
          resolve({
            activeLabel: document.activeElement?.getAttribute("aria-label") ?? null,
            animationCount: dialog?.getAnimations().length ?? -1,
            dialogVisible: dialog !== null && dialog.getClientRects().length > 0,
          });
        });
      }),
  );

  expect(state).toEqual({ activeLabel: "Search commands", animationCount: 0, dialogVisible: true });
});

test("palette filters permissions, fuzzy-highlights, navigates with arrows, and gates destructive actions", async ({
  page,
}) => {
  await page.goto("/");
  await page.locator(".app-shell").waitFor();
  const dialog = await openCommandMenu(page);

  await expect(dialog.getByText("Manage organization", { exact: true })).toHaveCount(0);
  await expect(dialog.getByText("Archive current view", { exact: true })).toHaveCount(0);
  await page.keyboard.down("Alt");
  await expect(dialog.getByText("Archive current view", { exact: true })).toBeVisible();
  await page.keyboard.up("Alt");

  const search = page.getByRole("combobox", { name: "Search commands" });
  await search.fill("gto");
  const record = dialog.getByRole("option", { name: "Go to Organization" });
  await expect(record.locator("mark")).toHaveCount(3);
  await search.press("ArrowDown");
  await expect(record).toHaveAttribute("aria-selected", "false");
  await search.press("ArrowUp");
  await expect(record).toHaveAttribute("aria-selected", "true");
  await search.press("Enter");

  await expect(page.getByRole("heading", { level: 1, name: "Organization" })).toBeVisible();
  await expect(page.getByRole("main")).toBeFocused();
});

test("pressing c does nothing; Create project is run from the command menu by keyboard", async ({ page }) => {
  await page.goto("/");
  await page.locator(".app-shell").waitFor();
  await expect(page).toHaveTitle("Home");
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  await page.keyboard.press("c");
  const dialog = await openCommandMenu(page); // a later key has been handled, so "c" has too
  await expect(dialog).toBeVisible();
  await expect(page).toHaveURL(/\/$/);
  await expect(dialog.locator("kbd")).toHaveCount(0);

  await page.keyboard.type("Create project");
  await expect(dialog.getByRole("option", { name: "Create project", exact: true })).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { level: 1, name: "Create project" })).toBeVisible();
  await expect(page.getByTestId("route-announcer")).toHaveText("Create project");
  await expect(page.getByRole("main")).toBeFocused();
});

test("an unknown address is titled Page Not Found", async ({ page }) => {
  await page.route("**/api/v1/auth/sessions", route => route.fulfill({ json: [] }));
  await page.goto("/no-such-page");
  await expect(page.getByRole("heading", { name: "We could not find that page" })).toBeVisible();
  await expect(page).toHaveTitle("Page Not Found");
});

test("route navigation focuses main, announces the title, and keeps every breadcrumb a link", async ({ page }) => {
  await page.goto("/");
  await page.locator(".app-shell").waitFor();
  await page.getByRole("link", { name: "Purchase orders", exact: true }).click();

  await expect(page).toHaveTitle("Purchase orders");
  await expect(page.getByRole("main")).toBeFocused();
  await expect(page.getByTestId("route-announcer")).toHaveText("Purchase orders");
  const breadcrumbs = page.getByRole("navigation", { name: "Breadcrumb" });
  // Only the organization and the page: a list belongs to no one unit or project.
  await expect(breadcrumbs.getByRole("link")).toHaveCount(2);
  await expect(breadcrumbs.getByRole("link", { name: "Purchase orders" })).toBeVisible();

  await page.getByRole("link", { name: "Projects", exact: true }).click();
  await expect(page).toHaveTitle("Projects");
  await expect(page.getByRole("main")).toBeFocused();
  await expect(page.getByTestId("route-announcer")).toHaveText("Projects");

  await page.goBack();
  await expect(page).toHaveTitle("Purchase orders");
  await expect(page.getByRole("heading", { level: 1, name: "Purchase orders" })).toBeVisible();
});

test("the first line of a screen stands clear of the rule under its heading", async ({ page }) => {
  await page.goto("/reporting/exports");
  await page.locator(".page-heading + *").waitFor();
  const gap = await page.evaluate(() => {
    const heading = document.querySelector(".page-heading")!;
    return heading.nextElementSibling!.getBoundingClientRect().top - heading.getBoundingClientRect().bottom;
  });
  expect(gap).toBeGreaterThanOrEqual(12);
});

test("mobile drawer navigation leaves route-change focus on main", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 900 });
  await page.goto("/");
  await page.locator(".app-shell").waitFor();

  await page.getByRole("button", { name: "Open navigation" }).click();
  const drawer = page.getByRole("dialog", { name: "Navigation" });
  await drawer.getByRole("link", { name: "Purchase orders", exact: true }).click();

  await expect(drawer).toHaveCount(0);
  await expect(page.getByRole("main")).toBeFocused();
  await expect(page.getByTestId("route-announcer")).toHaveText("Purchase orders");
});

test("breadcrumb focus glow is not clipped by its focusable anchor", async ({ page }) => {
  await page.goto("/purchase-orders");
  await page.locator(".app-shell").waitFor();
  const breadcrumb = page.getByRole("navigation", { name: "Breadcrumb" });
  const organization = breadcrumb.getByRole("link").first();
  await organization.focus();

  await expect(organization).toBeFocused();
  expect(
    await organization.evaluate((link) => ({
      anchorOverflow: getComputedStyle(link).overflow,
      glow: getComputedStyle(link).boxShadow,
      labelOverflow: getComputedStyle(link.firstElementChild!).overflow,
    })),
  ).toEqual({
    anchorOverflow: "visible",
    glow: expect.not.stringMatching(/^none$/),
    labelOverflow: "hidden",
  });
});

test("Escape closes only the topmost layer and restores focus at each level", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 900 });
  await page.goto("/");
  await page.locator(".app-shell").waitFor();

  const navigationTrigger = page.getByRole("button", { name: "Open navigation" });
  await navigationTrigger.click();
  const drawer = page.getByRole("dialog", { name: "Navigation" });
  await expect(drawer).toBeVisible();

  await page.keyboard.press("Control+k");
  await expect(page.getByRole("dialog", { name: "Command menu" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog", { name: "Command menu" })).toHaveCount(0);
  // Focus returns to the drawer asynchronously after the menu unmounts; poll instead of racing it.
  await expect
    .poll(() => drawer.evaluate((element) => element.contains(document.activeElement)))
    .toBe(true);

  await page.keyboard.press("Escape");
  await expect(drawer).toHaveCount(0);
  await expect(navigationTrigger).toBeFocused();
});

for (const width of [375, 768, 1024, 1440]) {
  test(`shell is responsive without horizontal page scroll at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    // E15-S14: "/" is Home with two crumbs; this case measures the three-level trail.
    await page.goto("/projects/new");
    await page.locator(".app-shell").waitFor();

    const dimensions = await page.evaluate(() => ({
      clientWidth: document.documentElement.clientWidth,
      scrollWidth: document.documentElement.scrollWidth,
    }));
    expect(dimensions.scrollWidth).toBeLessThanOrEqual(dimensions.clientWidth);

    const desktopSidebar = page.getByLabel("Primary sidebar");
    if (width < 768) {
      await expect(desktopSidebar).toBeHidden();
      await expect(page.getByRole("button", { name: "Open navigation" })).toBeVisible();
      await expect(page.getByRole("navigation", { name: "Breadcrumb" }).getByRole("link")).toHaveCount(3);
    } else {
      await expect(desktopSidebar).toBeVisible();
      await expect(desktopSidebar).toHaveCSS("width", width < 1024 ? "56px" : "240px");
    }
  });
}

for (const theme of ["light", "dark"] as const) {
  test(`axe passes on the shell in ${theme} theme`, async ({ page }) => {
    await page.addInitScript((selectedTheme) => {
      localStorage.setItem("xlr8flo.theme", selectedTheme);
    }, theme);
    await page.goto("/");
    await page.locator(".app-shell").waitFor();

    const results = await new AxeBuilder({ page }).analyze();
    expect(results.violations).toEqual([]);
  });
}

test("greyscale leaves active navigation text and a non-colour indicator", async ({ page }) => {
  await page.goto("/projects");
  await page.locator(".app-shell").waitFor();
  await page.locator("html").evaluate((root) => {
    root.style.filter = "grayscale(1)";
  });

  const active = page.getByRole("link", { name: "Projects", exact: true }).first();
  await expect(active).toHaveAttribute("aria-current", "page");
  expect(await active.evaluate((link) => getComputedStyle(link, "::before").width)).toBe("2px");
  await expect(page.getByRole("heading", { level: 1, name: "Projects" })).toBeVisible();
});

test("all shell landmarks are labelled", async ({ page }) => {
  await page.goto("/");
  await page.locator(".app-shell").waitFor();
  await expect(page.getByRole("complementary", { name: "Primary sidebar" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Lifecycle modules" })).toBeVisible();
  await expect(page.getByRole("banner", { name: "Application header" })).toBeVisible();
  await expect(page.getByRole("main")).toBeVisible();

  await page.setViewportSize({ width: 375, height: 900 });
  await page.getByRole("button", { name: "Open navigation" }).click();
  await expect(page.getByRole("complementary", { name: "Mobile primary sidebar" })).toBeVisible();
});

test("E13-S33 first route focuses main, but never takes focus from a control the route already focused", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("main")).toBeFocused();
  // A deep link that already focused a control before the shell mounts (the session probe is async).
  await page.addInitScript(() => {
    document.addEventListener("DOMContentLoaded", () => {
      const control = document.createElement("button");
      control.id = "deep-link-control"; control.textContent = "Already focused";
      document.body.append(control); control.focus();
    });
  });
  await page.goto("/budget");
  await page.locator("#main-content").waitFor();
  await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))); // the shell's focus frame has run
  await expect(page.locator("#deep-link-control")).toBeFocused();
});

// These pre-auth-story fixtures represent a signed-in operator.
test.beforeEach(async ({ page }) => {
  await page.route("**/api/v1/auth/sessions", route => route.fulfill({ status: 200, contentType: "application/json", body: "[]" }));
});

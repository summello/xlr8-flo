import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";

const storageKey = "xlr8flo.theme";

test("system and explicit theme states resolve in both directions", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await page.goto("/");

  await expect(page.locator("html")).not.toHaveAttribute("data-theme");
  expect(await page.locator("html").evaluate((root) => getComputedStyle(root).colorScheme)).toBe(
    "dark",
  );

  await page.evaluate((key) => localStorage.setItem(key, "light"), storageKey);
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  expect(await page.locator("html").evaluate((root) => getComputedStyle(root).colorScheme)).toBe(
    "light",
  );

  await page.emulateMedia({ colorScheme: "light" });
  await page.evaluate((key) => localStorage.setItem(key, "dark"), storageKey);
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  expect(await page.locator("html").evaluate((root) => getComputedStyle(root).colorScheme)).toBe(
    "dark",
  );

  await page.evaluate((key) => localStorage.removeItem(key), storageKey);
  await page.reload();
  await expect(page.locator("html")).not.toHaveAttribute("data-theme");
  expect(await page.locator("html").evaluate((root) => getComputedStyle(root).colorScheme)).toBe(
    "light",
  );
});

test("the token baseline is accessible and paints its own background", async ({ page }) => {
  await page.goto("/");
  // goto resolves before the SPA mounts; under load the count below ran on an empty shell.
  await expect(page.locator("a, button, input, select, textarea, [tabindex]").first()).toBeVisible();

  const paint = await page.locator("body").evaluate((body) => {
    // Build minification changes token spelling; compare browser-resolved colours.
    const probe = document.createElement("span");
    probe.style.backgroundColor = "var(--canvas)";
    body.append(probe);
    const canvas = getComputedStyle(probe).backgroundColor;
    probe.remove();
    return { background: getComputedStyle(body).backgroundColor, canvas };
  });
  expect(paint.background).toBe(paint.canvas);
  expect(await page.locator("a, button, input, select, textarea, [tabindex]").count()).toBeGreaterThan(0);

  const results = await new AxeBuilder({ page }).analyze();
  expect(results.violations).toEqual([]);
});

test("the axe harness reports seeded image and input violations", async ({ page }) => {
  await page.goto("/");
  await page.evaluate(() => {
    const fragment = document.createElement("div");
    fragment.id = "seeded-a11y-violation";
    fragment.innerHTML = '<img src="/favicon.svg"><input type="text">';
    document.body.append(fragment);
  });

  const results = await new AxeBuilder({ page }).include("#seeded-a11y-violation").analyze();
  expect(results.violations.map((violation) => violation.id)).toEqual(
    expect.arrayContaining(["image-alt", "label"]),
  );
});

for (const width of [375, 768, 1024, 1440]) {
  test(`does not create horizontal page scroll at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ height: 900, width });
    await page.goto("/");

    const dimensions = await page.evaluate(() => ({
      clientWidth: document.documentElement.clientWidth,
      scrollWidth: document.documentElement.scrollWidth,
    }));
    expect(dimensions.scrollWidth).toBeLessThanOrEqual(dimensions.clientWidth);
  });
}

async function seedDarkAndWatch(page: Page) {
  await page.addInitScript((key) => {
    const w = window as unknown as { __csp: string[]; __themeAtDcl: string | null };
    w.__csp = [];
    w.__themeAtDcl = null;
    document.addEventListener("securitypolicyviolation", (event) => {
      w.__csp.push(`${event.violatedDirective} ${event.blockedURI} ${event.sourceFile}:${event.lineNumber}`);
    });
    document.addEventListener("DOMContentLoaded", () => {
      w.__themeAtDcl = document.documentElement.getAttribute("data-theme");
    });
    // Seed only the first load; later navigations keep what the app stores.
    if (sessionStorage.getItem("seeded") === null) {
      sessionStorage.setItem("seeded", "1");
      localStorage.setItem(key, "dark");
    }
  }, storageKey);
}

async function seen(page: Page) {
  return page.evaluate(() => {
    const w = window as unknown as { __csp: string[]; __themeAtDcl: string | null };
    return { csp: w.__csp, theme: w.__themeAtDcl };
  });
}

test("the app loads under the production CSP with zero violations", async ({ page }) => {
  await seedDarkAndWatch(page);
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (/Content Security Policy|violates/i.test(message.text())) consoleErrors.push(message.text());
  });

  for (const path of ["/", "/sign-in"]) {
    const response = await page.goto(path);
    expect(response?.headers()["content-security-policy"], "preview must serve the _headers CSP").toContain(
      "script-src 'self';",
    );
    await page.reload();
    expect((await seen(page)).csp, `CSP violations on ${path}`).toEqual([]);
  }
  expect(consoleErrors).toEqual([]);
});

test("only /theme-init.js can set the stored theme before first paint", async ({ page }) => {
  await seedDarkAndWatch(page);
  // Without the app bundle, anything that sets data-theme by DOMContentLoaded is the pre-paint script.
  await page.route("**/assets/*.js", (route) => route.abort());

  for (const path of ["/", "/sign-in"]) {
    await page.goto(path);
    await page.reload();
    const result = await seen(page);
    expect(result.theme, `data-theme at DOMContentLoaded on ${path}`).toBe("dark");
    expect(result.csp, `CSP violations on ${path}`).toEqual([]);
  }
});

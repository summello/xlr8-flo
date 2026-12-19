import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const PAGES = [
  ["/terms", "Terms of Service"],
  ["/privacy", "Privacy Policy"],
  ["/subprocessors", "Subprocessors"],
] as const;

const apiCalls = (page: Page) => {
  const calls: string[] = [];
  page.on("request", (request) => { if (new URL(request.url()).pathname.startsWith("/api/")) calls.push(request.url()); });
  return calls;
};

for (const [path, title] of PAGES) {
  for (const theme of ["light", "dark"] as const) {
    for (const width of [375, 1440]) {
      test(`${path} is public, readable and axe clean at ${width}px in ${theme}`, async ({ page }) => {
        await page.setViewportSize({ width, height: 900 });
        await page.addInitScript((selected) => { localStorage.setItem("xlr8flo.theme", selected); }, theme);
        const calls = apiCalls(page);
        await page.goto(path);
        await expect(page.getByRole("heading", { level: 1 })).toHaveText(title);
        await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
        await expect(page.getByText("Draft. Not yet in force.")).toBeVisible();
        await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
        await page.waitForLoadState("networkidle");
        const results = await new AxeBuilder({ page }).analyze();
        expect(results.violations).toEqual([]);
        expect(calls).toEqual([]);
      });
    }
  }
}

test("the sign-in footer links are reachable by keyboard", async ({ page }) => {
  await page.route("**/api/**", (route) => route.fulfill({ status: 401, contentType: "application/problem+json", body: "{}" }));
  await page.goto("/sign-in");
  await page.getByRole("link", { name: "Service Status" }).focus();
  for (const [path, title] of PAGES) {
    await page.keyboard.press("Tab");
    await expect(page.getByRole("link", { name: title })).toBeFocused();
    await expect(page.getByRole("link", { name: title })).toHaveAttribute("href", path);
  }
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Subprocessors");
});

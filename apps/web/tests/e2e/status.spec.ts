import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Request } from "@playwright/test";

/** Every `/api` request the page makes is recorded; only healthz is ever answered with success. */
async function stub(page: Page, status: () => number | "hang") {
  const requests: Request[] = [];
  await page.route("**/api/**", async (route) => {
    requests.push(route.request());
    const answer = status();
    if (answer !== "hang") await route.fulfill({ status: answer, contentType: "application/json", body: "{}" });
  });
  return requests;
}
const paths = (requests: Request[]) => requests.map((request) => new URL(request.url()).pathname);

for (const who of ["signed out", "signed in"] as const) {
  test(`${who}: only /api/healthz is requested, without a cookie`, async ({ page, context, baseURL }) => {
    if (who === "signed in") await context.addCookies([{ name: "flo_session", value: "fixture-session", url: baseURL! }]);
    const requests = await stub(page, () => 200);
    await page.goto("/status");
    await expect(page.getByRole("heading", { level: 1, name: "Service Status" })).toBeVisible();
    await expect(page.getByRole("status")).toHaveText("Application: Operational");
    await page.waitForLoadState("networkidle");
    expect(paths(requests)).toEqual(["/api/healthz"]);
    expect((await requests[0]!.allHeaders()).cookie).toBeUndefined();
  });
}

test("503 and 200 each show icon and words; Check again sends one more request", async ({ page }) => {
  let status = 503;
  const requests = await stub(page, () => status);
  await page.goto("/status");
  await expect(page.getByRole("status")).toHaveText("Application: Not Responding");
  await expect(page.getByRole("status").locator("svg")).toHaveCount(1);
  status = 200;
  await page.getByRole("button", { name: "Check again" }).click();
  await expect(page.getByRole("status")).toHaveText("Application: Operational");
  await expect(page.getByRole("status").locator("svg")).toHaveCount(1);
  await expect(page.getByRole("button", { name: "Check again" })).toBeFocused();
  expect(paths(requests)).toEqual(["/api/healthz", "/api/healthz"]);
});

test("no answer in 10 s is Not Responding, and nothing asks again", async ({ page }) => {
  await page.clock.install();
  const requests = await stub(page, () => "hang");
  await page.goto("/status");
  await expect(page.getByRole("status")).toHaveText("Application: Checking");
  await page.clock.runFor(10_000);
  await expect(page.getByRole("status")).toHaveText("Application: Not Responding");
  await page.clock.fastForward("10:00");
  expect(requests).toHaveLength(1);
});

test("an answered check is not repeated after ten minutes", async ({ page }) => {
  await page.clock.install();
  const requests = await stub(page, () => 200);
  await page.goto("/status");
  await expect(page.getByRole("status")).toHaveText("Application: Operational");
  await page.clock.fastForward("10:00");
  await page.waitForLoadState("networkidle");
  expect(requests).toHaveLength(1);
});

for (const theme of ["light", "dark"] as const) {
  for (const width of [375, 1440]) {
    test(`axe, one h1 and no sideways scroll, ${theme} at ${width}`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.addInitScript((selected) => localStorage.setItem("xlr8flo.theme", selected), theme);
      await stub(page, () => 200);
      await page.goto("/status");
      await expect(page.getByRole("status")).toHaveText("Application: Operational");
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      for (const control of [page.getByRole("button", { name: "Check again" }), page.getByRole("link", { name: "Go to sign in" })]) {
        expect((await control.boundingBox())!.height).toBeGreaterThanOrEqual(43.9);
      }
    });
  }
}

test("keyboard: sign-in footer to the status page, Check again, and back", async ({ page }) => {
  await page.route("**/api/v1/auth/**", (route) =>
    route.fulfill({ status: 401, contentType: "application/json", body: JSON.stringify({ status: 401, type: "/unauthorized", correlation_id: "fixture" }) }));
  await page.route("**/api/healthz", (route) => route.fulfill({ status: 200, body: "{}" }));
  const tabTo = async (name: string, role: "link" | "button") => {
    const target = page.getByRole(role, { name, exact: true });
    for (let step = 0; step < 12 && !(await target.evaluate((node) => node === document.activeElement)); step++) await page.keyboard.press("Tab");
    await expect(target).toBeFocused();
  };
  await page.goto("/sign-in");
  await expect(page.getByRole("heading", { level: 1, name: "Sign In" })).toBeVisible();
  await tabTo("Service Status", "link");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/status$/);
  await expect(page.getByRole("status")).toHaveText("Application: Operational");
  await tabTo("Check again", "button");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("status")).toHaveText("Application: Operational");
  await tabTo("Go to sign in", "link");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/sign-in$/);
});

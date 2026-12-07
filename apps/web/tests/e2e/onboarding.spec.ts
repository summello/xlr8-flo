import { expect, test } from "@playwright/test";

import { TERMS } from "../../src/help/terms";
import { ETAG, stubTour } from "./onboarding-fixture";
import { keyboardFocus } from "./helpers";

test.setTimeout(90_000);

const dialog = (page: import("@playwright/test").Page) => page.getByRole("dialog");
const next = (page: import("@playwright/test").Page) => dialog(page).locator(".tour-next");

test("keyboard only: pending opens on Next, Enter finishes, one PATCH completed, focus on main", async ({ page }) => {
  const stub = await stubTour(page, "pending");
  await page.goto("/budget");
  await expect(dialog(page)).toBeVisible();
  await expect(next(page)).toBeFocused();
  await expect(dialog(page)).toContainText("Step 1 of 9");
  await page.keyboard.press("Enter");
  await expect(dialog(page)).toContainText("Step 2 of 9");
  await expect(dialog(page)).toContainText(TERMS.reserved.text);
  for (let n = 3; n <= 9; n++) { await page.keyboard.press("Enter"); await expect(dialog(page)).toContainText(`Step ${n} of 9`); }
  await expect(next(page)).toHaveText("Finish");
  await page.keyboard.press("Enter");
  await expect(dialog(page)).toHaveCount(0);
  await expect.poll(() => stub.patches.length).toBe(1);
  expect(stub.patches[0]!.body).toEqual({ onboarding_tour: "completed" });
  expect(stub.patches[0]!.headers["if-match"]).toBe(ETAG);
  expect(stub.patches[0]!.headers["x-csrf-token"]).toBeTruthy();
  await expect(page.locator("#main-content")).toBeFocused();
});

test("Esc on step 1 dismisses with one PATCH; Back from step 2 leaves focus on Next", async ({ page }) => {
  const stub = await stubTour(page, "pending");
  await page.goto("/budget");
  await expect(next(page)).toBeFocused();
  await page.keyboard.press("Enter");
  await dialog(page).getByRole("button", { name: "Back" }).click();
  await expect(dialog(page)).toContainText("Step 1 of 9");
  await expect(next(page)).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(dialog(page)).toHaveCount(0);
  await expect.poll(() => stub.patches.length).toBe(1);
  expect(stub.patches[0]!.body).toEqual({ onboarding_tour: "dismissed" });
});

for (const state of ["dismissed", "completed", undefined]) {
  test(`/me ${state ?? "without the field"} opens nothing and never asks for steps`, async ({ page }) => {
    const stub = await stubTour(page, state);
    await page.goto("/budget");
    await page.locator("#main-content").waitFor();
    await page.waitForLoadState("networkidle");
    await expect(dialog(page)).toHaveCount(0);
    expect(stub.tourRequests).toBe(0);
  });
}

test("a failed steps fetch while pending opens nothing and writes nothing", async ({ page }) => {
  const stub = await stubTour(page, "pending");
  stub.failTour = true;
  await page.goto("/budget");
  await page.waitForLoadState("networkidle");
  await expect(dialog(page)).toHaveCount(0);
  expect(stub.patches).toHaveLength(0);
});

test("replay: no PATCH, focus returns to the Account menu; failure shows Try again", async ({ page }) => {
  const stub = await stubTour(page, "completed");
  await page.goto("/budget");
  const summary = page.getByText("Account menu", { exact: true });
  await summary.click();
  await page.getByRole("button", { name: "Take the tour" }).click();
  await expect(dialog(page)).toBeVisible();
  await expect(next(page)).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(dialog(page)).toHaveCount(0);
  await expect(summary).toBeFocused();
  expect(stub.patches).toHaveLength(0);

  stub.failTour = true;
  await summary.click();
  await page.getByRole("button", { name: "Take the tour" }).click();
  await expect(dialog(page)).toContainText("Tour not loaded");
  await expect(dialog(page).getByRole("button", { name: "Try again" })).toBeFocused();
  stub.failTour = false;
  await page.keyboard.press("Enter");
  await expect(dialog(page)).toContainText("Step 1 of 9");
  await expect(next(page)).toBeFocused();
  expect(stub.patches).toHaveLength(0);
});

test("the web shows exactly the steps the server sends", async ({ page }) => {
  await stubTour(page, "pending", ["welcome", "terms", "finish"]);
  await page.goto("/budget");
  await expect(dialog(page)).toContainText("Step 1 of 3");
  await expect(dialog(page)).not.toContainText("Decide what waits for you");
});

test("c while the tour is open does not navigate", async ({ page }) => {
  await stubTour(page, "pending");
  await page.goto("/budget");
  await expect(dialog(page)).toBeVisible();
  const url = page.url();
  await page.keyboard.press("c");
  expect(page.url()).toBe(url);
});

for (const size of [{ width: 375, height: 667 }, { width: 768, height: 900 }]) {
  test(`fits the viewport at ${size.width}px with 44px controls and no static motion`, async ({ page }) => {
    await page.setViewportSize(size);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await stubTour(page, "pending");
    await page.goto("/budget");
    await expect(dialog(page)).toBeVisible();
    const box = (await dialog(page).boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(size.width + 0.5);
    expect(box.y + box.height).toBeLessThanOrEqual(size.height + 0.5);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    for (const button of await dialog(page).getByRole("button").all()) {
      expect((await button.boundingBox())!.height).toBeGreaterThanOrEqual(43.9);
    }
    const style = await dialog(page).evaluate(node => { const s = getComputedStyle(node); return { transform: s.transform, animations: node.getAnimations().length }; });
    expect(style.transform).toBe("none");
    expect(style.animations).toBe(0);
  });
}

test("keyboardFocus reaches Skip tour inside the dialog", async ({ page }) => {
  await stubTour(page, "pending");
  await page.goto("/budget");
  await keyboardFocus(page, dialog(page).getByRole("button", { name: "Skip tour" }));
});

test("pending with a failed automatic fetch: Account menu replay then close writes nothing", async ({ page }) => {
  const stub = await stubTour(page, "pending");
  stub.failTour = true;
  await page.goto("/budget");
  await page.waitForLoadState("networkidle");
  stub.failTour = false;
  await page.getByText("Account menu", { exact: true }).click();
  await page.getByRole("button", { name: "Take the tour" }).click();
  await expect(dialog(page)).toContainText("Step 1 of 9");
  await page.keyboard.press("Escape");
  await expect(dialog(page)).toHaveCount(0);
  await page.getByText("Account menu", { exact: true }).click();
  await page.getByRole("button", { name: "Take the tour" }).click();
  await dialog(page).getByRole("button", { name: "Skip tour" }).click();
  await page.waitForLoadState("networkidle");
  expect(stub.patches).toHaveLength(0);
});

test("auto-opened run writes once even when it is closed then replayed and closed", async ({ page }) => {
  const stub = await stubTour(page, "pending");
  await page.goto("/budget");
  await expect(dialog(page)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog(page)).toHaveCount(0);
  await page.getByText("Account menu", { exact: true }).click();
  await page.getByRole("button", { name: "Take the tour" }).click();
  await page.keyboard.press("Escape");
  await expect(dialog(page)).toHaveCount(0);
  await page.waitForLoadState("networkidle");
  expect(stub.patches).toHaveLength(1);
  expect(stub.patches[0]!.body).toEqual({ onboarding_tour: "dismissed" });
});

test("a held automatic steps response released during a replay neither reopens nor arms the save", async ({ page }) => {
  const stub = await stubTour(page, "pending");
  let release!: () => void;
  stub.holdNext = new Promise<void>(resolve => { release = resolve; });
  await page.goto("/budget");
  await expect.poll(() => stub.tourRequests).toBe(1); // the automatic request is now held
  await page.getByText("Account menu", { exact: true }).click();
  await page.getByRole("button", { name: "Take the tour" }).click();
  await expect(dialog(page)).toContainText("Step 1 of 9");
  release();
  await page.waitForLoadState("networkidle");
  await expect(dialog(page)).toContainText("Step 1 of 9");
  await page.keyboard.press("Escape");
  await expect(dialog(page)).toHaveCount(0);
  await page.waitForLoadState("networkidle");
  expect(stub.patches).toHaveLength(0);
});

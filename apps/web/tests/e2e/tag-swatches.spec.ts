import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

import { TAG_SWATCHES, swatchLabel } from "../../src/components/tags/swatches";

const path = "/_dev/tag-swatches";

test.beforeEach(async ({ page }) => {
  await page.route("**/api/v1/auth/sessions", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: "[]" }),
  );
});

async function open(page: import("@playwright/test").Page) {
  await page.goto(path);
  await page.locator(".app-shell").waitFor();
  await page.waitForLoadState("networkidle");
}

test("offers exactly the fourteen swatches, none chosen, with no free entry", async ({ page }) => {
  await open(page);
  await expect(page.getByRole("heading", { level: 1, name: "Tag swatches" })).toBeVisible();
  const group = page.getByRole("group", { name: "Tag colour" });
  const radios = group.getByRole("radio");
  await expect(radios).toHaveCount(14);
  for (const [index, swatch] of TAG_SWATCHES.entries()) {
    await expect(radios.nth(index)).toHaveAccessibleName(swatchLabel(swatch));
    await expect(radios.nth(index)).not.toBeChecked();
  }
  await expect(page.getByTestId("tag-swatch-chosen")).toHaveText("No colour chosen. The tag takes one from its name.");
  await expect(page.locator(".swatch-picker").getByRole("textbox")).toHaveCount(0);
  await expect(page.locator(".swatch-picker svg")).toHaveCount(0);
});

test("keyboard only: Tab from main reaches the first radio, Space chooses, arrows move the choice", async ({ page }) => {
  await open(page);
  // The shell moves focus to <main> when the route loads (useFocusOnRouteChange), so one Tab reaches the picker.
  await expect(page.getByRole("main")).toBeFocused();
  await page.keyboard.press("Tab");
  const slate = page.getByRole("radio", { name: "Slate" });
  await expect(slate).toBeFocused();
  await expect.poll(() => slate.evaluate((el) => getComputedStyle(el).outlineStyle)).not.toBe("none");
  await page.keyboard.press("Space");
  await expect(slate).toBeChecked();
  await expect(page.getByTestId("tag-swatch-chosen")).toHaveText("Chosen: Slate");
  await page.keyboard.press("ArrowRight");
  const blue = page.getByRole("radio", { name: "Blue" });
  await expect(blue).toBeChecked();
  await expect(blue).toBeFocused();
  await expect(page.getByTestId("tag-swatch-chosen")).toHaveText("Chosen: Blue");
});

for (const theme of ["light", "dark"] as const) {
  test(`chips resolve their swatch tokens and pass axe in ${theme} theme`, async ({ page }) => {
    await page.addInitScript((selected) => localStorage.setItem("xlr8flo.theme", selected), theme);
    await open(page);
    for (const swatch of ["gold", "violet"]) {
      const result = await page.locator(`.swatch-picker .tag[data-swatch="${swatch}"]`).evaluate((chip, id) => {
        const resolve = (value: string, property: "color" | "backgroundColor") => {
          const probe = document.createElement("span");
          probe.style[property] = value;
          document.body.append(probe);
          const resolved = getComputedStyle(probe)[property];
          probe.remove();
          return resolved;
        };
        const style = getComputedStyle(chip);
        return {
          background: [style.backgroundColor, "rgba(0, 0, 0, 0)"],
          border: [style.borderTopColor, resolve(`var(--tag-${id})`, "color")],
          colour: [style.color, resolve(`var(--tag-${id})`, "color")],
          dot: [
            getComputedStyle(chip.querySelector(".tag-dot")!).backgroundColor,
            resolve(`var(--tag-${id})`, "backgroundColor"),
          ],
        };
      }, swatch);
      expect(result.colour[0]).toBe(result.colour[1]);
      expect(result.background[0]).toBe(result.background[1]);
      expect(result.border[0]).toBe(result.border[1]);
      expect(result.dot[0]).toBe(result.dot[1]);
    }
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

test("a swatch is a round chip with a dot, unlike the status pill", async ({ page }) => {
  await open(page);
  const geometry = await page.locator(".swatch-picker .tag").first().evaluate((chip) => {
    const root = getComputedStyle(document.documentElement);
    const style = getComputedStyle(chip);
    return {
      dotWidth: getComputedStyle(chip.querySelector(".tag-dot")!).width,
      height: style.height,
      pillRadius: root.getPropertyValue("--pill-radius").trim(),
      radius: style.borderRadius,
      tokens: {
        dot: root.getPropertyValue("--tag-dot").trim(),
        height: root.getPropertyValue("--pill-h").trim(),
        radius: root.getPropertyValue("--tag-radius").trim(),
      },
    };
  });
  expect(geometry.radius).toBe(geometry.tokens.radius);
  expect(geometry.radius).not.toBe(geometry.pillRadius);
  expect(geometry.height).toBe(geometry.tokens.height);
  expect(geometry.dotWidth).toBe(geometry.tokens.dot);
});

test("greyscale keeps names and the checked state", async ({ page }) => {
  await open(page);
  await page.locator("html").evaluate((root) => {
    root.style.filter = "saturate(0)";
  });
  for (const swatch of TAG_SWATCHES) {
    await expect(page.locator(`.swatch-picker .tag[data-swatch="${swatch}"]`)).toHaveText(swatchLabel(swatch));
  }
  await page.getByRole("radio", { name: "Teal" }).check();
  await expect(page.getByRole("radio", { name: "Teal" })).toBeChecked();
  await expect(page.getByTestId("tag-swatch-chosen")).toHaveText("Chosen: Teal");
});

for (const width of [375, 768, 1024, 1440]) {
  test(`no horizontal scroll and touch-sized options at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await open(page);
    const dimensions = await page.evaluate(() => ({
      client: document.documentElement.clientWidth,
      scroll: document.documentElement.scrollWidth,
    }));
    expect(dimensions.scroll).toBeLessThanOrEqual(dimensions.client);
    if (width < 1024) {
      for (const option of await page.locator(".swatch-option").all()) {
        expect((await option.boundingBox())!.height).toBeGreaterThanOrEqual(43.99);
      }
    }
  });
}

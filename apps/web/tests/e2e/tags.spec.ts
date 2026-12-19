import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const path = "/_dev/tag-swatches";
// TAG-012: each pill in a list carries its group as visually hidden context.
const inGroup = (...names: string[]) => names.map((name) => `Priority: ${name}`);

test.beforeEach(async ({ page }) => {
  await page.route("**/api/v1/auth/sessions", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: "[]" }),
  );
});

async function open(page: Page) {
  await page.goto(path);
  await page.locator(".app-shell").waitFor();
  await page.waitForLoadState("networkidle");
}

test("shows at most three tags, the rest behind +n, in order", async ({ page }) => {
  await open(page);
  await expect(page.getByTestId("row-0").locator(".tag-list")).toHaveCount(0);
  await expect(page.getByTestId("row-1").locator(".tag-list > li > .tag")).toHaveCount(1);
  await expect(page.getByTestId("row-3").locator(".tag-list > li > .tag")).toHaveCount(3);
  await expect(page.getByTestId("row-3").locator(".tag-more-button")).toHaveCount(0);
  const row4 = page.getByTestId("row-4");
  await expect(row4.locator(".tag-list > li > .tag")).toHaveText(inGroup("Strategic", "Regulatory", "High"));
  await expect(row4.getByRole("button", { name: "+1 more tags" })).toBeVisible();
  const row7 = page.getByTestId("row-7");
  await expect(row7.locator(".tag-list > li > .tag")).toHaveCount(3);
  await expect(row7.getByRole("button", { name: "+4 more tags" })).toBeVisible();
  for (const list of await page.locator(".tag-list").all()) {
    expect(await list.locator(":scope > li > .tag").count()).toBeLessThanOrEqual(3);
  }
});

test("TAG-012: a tag name is text, never HTML", async ({ page }) => {
  await open(page);
  await expect(page.getByTestId("row-3").locator(".tag").nth(2)).toHaveText("Priority: <b>x</b>");
  await expect(page.locator(".tag b")).toHaveCount(0);
});

test("TAG-010: round, outlined, untinted, weight 450, dot not icon", async ({ page }) => {
  await open(page);
  const g = await page.locator(".tag").first().evaluate((tag) => {
    const root = getComputedStyle(document.documentElement);
    const style = getComputedStyle(tag);
    return {
      bg: style.backgroundColor,
      borderStyle: style.borderTopStyle,
      borderWidth: style.borderTopWidth,
      dot: getComputedStyle(tag.querySelector(".tag-dot")!).width,
      height: style.height,
      radius: style.borderRadius,
      svgs: document.querySelectorAll(".tag svg").length,
      weight: style.fontWeight,
      t: {
        dot: root.getPropertyValue("--tag-dot").trim(),
        height: root.getPropertyValue("--pill-h").trim(),
        pillRadius: root.getPropertyValue("--pill-radius").trim(),
        radius: root.getPropertyValue("--tag-radius").trim(),
        weight: root.getPropertyValue("--tag-weight").trim(),
        labelWeight: root.getPropertyValue("--weight-label").trim(),
      },
    };
  });
  expect(g.radius).toBe(g.t.radius);
  expect(g.radius).not.toBe(g.t.pillRadius);
  expect(g.height).toBe(g.t.height);
  expect(g.borderStyle).toBe("solid");
  expect(g.borderWidth).toBe("1px");
  expect(g.bg).toBe("rgba(0, 0, 0, 0)");
  expect(g.dot).toBe(g.t.dot);
  expect(g.weight).toBe(g.t.weight);
  expect(g.weight).toBe("450");
  expect(g.weight).not.toBe(g.t.labelWeight);
  expect(g.svgs).toBe(0);
});

for (const theme of ["light", "dark"] as const) {
  test(`tags paint label, outline and dot in their swatch token in ${theme} theme, axe clean with +4 open`, async ({ page }) => {
    await page.addInitScript((selected) => localStorage.setItem("xlr8flo.theme", selected), theme);
    await open(page);
    const targets = [
      ...["gold", "violet"].map((id) => ({ id, selector: `.swatch-picker .tag[data-swatch="${id}"]` })),
      ...["teal", "indigo"].map((id) => ({ id, selector: `.tag-gallery-table .tag[data-swatch="${id}"]` })),
    ];
    for (const { id, selector } of targets) {
      const r = await page.locator(selector).first().evaluate((tag, swatch) => {
        const resolve = (value: string, property: "color" | "backgroundColor") => {
          const probe = document.createElement("span");
          probe.style[property] = value;
          document.body.append(probe);
          const resolved = getComputedStyle(probe)[property];
          probe.remove();
          return resolved;
        };
        const style = getComputedStyle(tag);
        return {
          border: style.borderTopColor,
          colour: style.color,
          dot: getComputedStyle(tag.querySelector(".tag-dot")!).backgroundColor,
          wantColour: resolve(`var(--tag-${swatch})`, "color"),
          wantDot: resolve(`var(--tag-${swatch})`, "backgroundColor"),
        };
      }, id);
      expect(r.colour).toBe(r.wantColour);
      expect(r.border).toBe(r.wantColour);
      expect(r.dot).toBe(r.wantDot);
    }
    await page.getByRole("button", { name: "+4 more tags" }).hover();
    await expect(page.locator(".tag-more-popover:popover-open")).toHaveCount(1);
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

test("hover opens the rest, the pointer can reach it, leaving closes it", async ({ page }) => {
  await open(page);
  const button = page.getByRole("button", { name: "+4 more tags" });
  await button.hover();
  const popover = page.locator(`[id="${(await button.getAttribute("aria-controls"))!}"]`);
  await expect(popover).toBeVisible();
  await expect(popover.evaluate((el) => el.matches(":popover-open"))).resolves.toBe(true);
  await expect(popover.locator(".tag")).toHaveText(inGroup("Regulatory", "Phase 2 Deferred", "High", "Évaluation"));
  const b = (await button.boundingBox())!;
  const p = (await popover.boundingBox())!;
  expect(p.x < b.x + b.width && p.x + p.width > b.x && p.y < b.y + b.height && p.y + p.height > b.y).toBe(false);
  // straight down onto the popover (a diagonal would leave the button sideways first), then across it
  await page.mouse.move(b.x + b.width / 2, p.y + 4, { steps: 10 });
  await page.mouse.move(p.x + p.width / 2, p.y + p.height / 2, { steps: 10 });
  await expect(popover).toBeVisible();
  await page.getByRole("heading", { level: 1 }).hover();
  await expect(popover).toBeHidden();
});

test("the open popover is not clipped by the scrolling table", async ({ page }) => {
  await open(page);
  const button = page.getByRole("button", { name: "+4 more tags" });
  await button.hover();
  const popover = page.locator(`[id="${(await button.getAttribute("aria-controls"))!}"]`);
  await expect(popover).toBeVisible();
  const scroller = (await page.getByTestId("tag-gallery-scroller").boundingBox())!;
  const p = (await popover.boundingBox())!;
  expect(p.y + p.height > scroller.y + scroller.height || p.y < scroller.y).toBe(true);
  const hit = await popover.locator(".tag").last().evaluate((tag) => {
    const r = tag.getBoundingClientRect();
    const el = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    return el !== null && tag.closest(".tag-more-popover")!.contains(el);
  });
  expect(hit).toBe(true);
});

test("keyboard only: focus opens, moving on closes, Escape closes and keeps focus, ring unclipped", async ({ page }) => {
  await open(page);
  await expect(page.getByRole("main")).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("radio", { name: "Slate" })).toBeFocused();
  await page.keyboard.press("Tab");
  const one = page.getByRole("button", { name: "+1 more tags" });
  const four = page.getByRole("button", { name: "+4 more tags" });
  const open1 = page.locator(".tag-more-popover:popover-open");
  await expect(one).toBeFocused();
  await expect.poll(() => one.evaluate((el) => getComputedStyle(el).outlineStyle)).not.toBe("none");
  await expect(open1).toHaveCount(1);
  await expect(open1.locator(".tag")).toHaveText(inGroup("Évaluation"));
  await page.keyboard.press("Tab");
  await expect(four).toBeFocused();
  await expect(open1).toHaveCount(1);
  await expect(open1.locator(".tag")).toHaveText(inGroup("Regulatory", "Phase 2 Deferred", "High", "Évaluation"));
  const unclipped = await four.evaluate((el) => {
    const r = el.getBoundingClientRect();
    for (let node = el.parentElement; node !== null; node = node.parentElement) {
      if (getComputedStyle(node).overflow === "visible") continue;
      const a = node.getBoundingClientRect();
      if (r.left - 8 < a.left || r.right + 8 > a.right || r.top - 8 < a.top || r.bottom + 8 > a.bottom) return false;
    }
    return true;
  });
  expect(unclipped).toBe(true);
  await page.keyboard.press("Escape");
  await expect(open1).toHaveCount(0);
  await expect(four).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(one).toBeFocused();
  await expect(open1).toHaveCount(1);
});

test("the hidden names are in the +n button's accessible description", async ({ page }) => {
  await open(page);
  const four = page.getByRole("button", { name: "+4 more tags" });
  for (const name of ["Regulatory", "Phase 2 Deferred", "High", "Évaluation"]) {
    await expect(four).toHaveAccessibleDescription(new RegExp(name));
  }
});

test.describe("touch", () => {
  test.use({ hasTouch: true });
  test("tap opens, tapping elsewhere closes", async ({ page }) => {
    await open(page);
    await page.getByRole("button", { name: "+1 more tags" }).tap();
    await expect(page.locator(".tag-more-popover:popover-open")).toHaveCount(1);
    await page.getByRole("heading", { level: 1 }).tap();
    await expect(page.locator(".tag-more-popover:popover-open")).toHaveCount(0);
  });
});

test("greyscale keeps names, dots, shape and weight", async ({ page }) => {
  await open(page);
  await page.locator("html").evaluate((root) => {
    root.style.filter = "saturate(0)";
  });
  for (const tag of await page.locator(".tag").all()) {
    expect((await tag.textContent())!.length).toBeGreaterThan(0);
    await expect(tag.locator(".tag-dot")).toHaveCount(1);
  }
  const s = await page.locator(".tag").first().evaluate((tag) => {
    const style = getComputedStyle(tag);
    return [style.borderTopStyle, style.fontWeight, style.backgroundColor];
  });
  expect(s).toEqual(["solid", "450", "rgba(0, 0, 0, 0)"]);
});

test("every tag and +n sits inside its compact row", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await open(page);
  const bad = await page.locator(".tag-gallery-table td").evaluateAll((cells) =>
    cells.flatMap((td) => {
      const c = td.getBoundingClientRect();
      return [...td.querySelectorAll(".tag-list > li > .tag, .tag-more-button")]
        .map((el) => el.getBoundingClientRect())
        .filter((r) => r.top < c.top || r.bottom > c.bottom).length;
    }),
  );
  expect(bad.every((n) => n === 0)).toBe(true);
});

for (const width of [375, 768, 1024, 1440]) {
  test(`no horizontal page scroll and touch-sized +n at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await open(page);
    const d = await page.evaluate(() => ({
      client: document.documentElement.clientWidth,
      scroll: document.documentElement.scrollWidth,
    }));
    expect(d.scroll).toBeLessThanOrEqual(d.client);
    if (width < 1024) {
      for (const button of await page.locator(".tag-more-button").all()) {
        const box = (await button.boundingBox())!;
        expect(box.width).toBeGreaterThanOrEqual(43.99);
        expect(box.height).toBeGreaterThanOrEqual(43.99);
      }
    }
  });
}

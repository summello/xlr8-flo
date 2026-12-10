import AxeBuilder from "@axe-core/playwright";
import { expect, type Locator, type Page } from "@playwright/test";

export const THEMES = ["light", "dark"] as const;
export type Theme = (typeof THEMES)[number];
const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

/** Theme from first paint, as the shell reads it from storage. */
export const useTheme = (page: Page, theme: Theme) =>
  page.addInitScript(t => localStorage.setItem("xlr8flo.theme", t), theme);

/** WCAG 2.4.7 + 2.4.11: the focused element is painted, inside the viewport, and not covered by other chrome (an ancestor under the point is the element's own cell or wrapper, not chrome). */
export async function focusOk(page: Page, step = "") {
  // Polled: a sheet that slides in is measured at rest, not mid-transition.
  await expect.poll(() => measure(page), { message: `focus obscured or hidden ${step}`, timeout: 1500, intervals: [50, 100, 200] }).toBeNull();
}

const measure = (page: Page) =>
  page.evaluate(() => {
    const el = document.activeElement as HTMLElement | null;
    if (!el || el === document.body || el === document.documentElement) return null;
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) return `${el.tagName} has no box`;
    if (r.bottom <= 0 || r.top >= innerHeight || r.right <= 0 || r.left >= innerWidth) return `${el.tagName} outside viewport`;
    const x = Math.min(Math.max(r.left + r.width / 2, 0), innerWidth - 1);
    const y = Math.min(Math.max(r.top + r.height / 2, 0), innerHeight - 1);
    const hit = document.elementFromPoint(x, y);
    const label = (el as HTMLInputElement).labels ? Array.from((el as HTMLInputElement).labels ?? []) : [];
    // A focusable mark inside a chart is drawn under its own gridlines; only chrome outside the chart can obscure it.
    if (hit && el.closest("svg")?.contains(hit)) return null;
    if (hit && (hit === el || el.contains(hit) || hit.contains(el) || label.some(l => l === hit || l.contains(hit)))) return null;
    return `${el.tagName}.${el.className} "${el.getAttribute("aria-label") ?? el.textContent?.slice(0, 30)}" is covered by ${hit?.tagName}.${hit?.className} "${hit?.textContent?.slice(0, 30)}"`;
  });

/** Press a key, then assert the new focus stop is visible and unobscured. */
export async function press(page: Page, key: string) {
  await page.keyboard.press(key);
  await focusOk(page, `after ${key}`);
}

/** Tab (never click) until `target` is focused; every stop on the way is checked and has an outline. */
export async function tabTo(page: Page, target: Locator) {
  for (let i = 0; i < 120; i++) {
    await press(page, "Tab");
    if (await target.evaluate(node => node === document.activeElement)) {
      await expect.poll(() => target.evaluate(n => getComputedStyle(n).outlineStyle)).not.toBe("none");
      return;
    }
  }
  throw new Error("Control is unreachable by keyboard");
}

/** tabTo, then activate with Enter. */
export async function activate(page: Page, target: Locator, key = "Enter") {
  await tabTo(page, target);
  await press(page, key);
}

/** Fill a text control by keyboard: Tab to it, type. */
export async function typeInto(page: Page, target: Locator, text: string) {
  await tabTo(page, target);
  await page.keyboard.type(text);
}

/** Axe at WCAG 2.2 AA in the page's current state. */
export async function axe(page: Page, state: string) {
  // Measured at rest from the top: a link scrolled half under the sticky header is a scroll position, not a target-size defect (focus is covered by focusOk).
  await page.evaluate(() => window.scrollTo(0, 0));
  const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
  expect(
    violations.map(v => `${v.id}: ${v.nodes.map(n => JSON.stringify(n.target) + " " + (n.any[0]?.message ?? "")).join(" | ")}`),
    `axe violations at ${state}`,
  ).toEqual([]);
}

/** 1.4.10 at 320 px and 1.4.4 at 640 px (a 1280 px window at 200 %): no sideways scroll, nothing clipped out of reach. */
export async function reflow(page: Page, route?: string) {
  const size = page.viewportSize() ?? { width: 1280, height: 720 };
  for (const width of [320, 640]) {
    await page.setViewportSize({ width, height: 720 });
    if (route) await page.goto(route);
    await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow, `horizontal scroll at ${width}px`).toBeLessThanOrEqual(0);
    const clipped = await page.evaluate(() => Array.from(document.querySelectorAll<HTMLElement>("main h1, main h2, main button, main label, main a")).filter(e => {
      const r = e.getBoundingClientRect();
      return r.width > 0 && r.right > innerWidth + 1 && getComputedStyle(e).position !== "fixed";
    }).map(e => e.textContent?.trim().slice(0, 30)));
    expect(clipped, `content past the right edge at ${width}px`).toEqual([]);
  }
  await page.setViewportSize(size);
}

/** Text of every live region, to compare before and after an async step (A11Y-007). */
export const live = (page: Page) =>
  page.evaluate(() => Array.from(document.querySelectorAll('[aria-live], [role="status"], [role="alert"]')).map(e => e.textContent ?? "").join("|"));

/** The live regions announce `text` (it appears inside a polite or assertive region). */
export async function announced(page: Page, text: string | RegExp) {
  await expect.poll(() => live(page), { message: "live region announcement" }).toMatch(typeof text === "string" ? new RegExp(text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")) : text);
}

/** 2.5.8: every interactive element is at least 24 x 24 CSS px, or has no other target within 24 px (axe's own rule). */
export async function targetSize(page: Page, state: string) {
  const { violations } = await new AxeBuilder({ page }).withRules(["target-size"]).analyze();
  expect(violations.map(v => v.nodes.map(n => `${JSON.stringify(n.target)} ${n.any[0]?.message ?? ""}`).join(" | ")), `target size at ${state}`).toEqual([]);
}

/** An accessible name that comes only from `title` is a failure: it is not announced reliably and is invisible on touch. */
export async function noTitleOnlyNames(page: Page, state: string) {
  const bad = await page.evaluate(() =>
    Array.from(document.querySelectorAll<HTMLElement>("button, a[href], input:not([type=hidden]), select, textarea, [role=button]"))
      .filter(e => {
        if (!e.getAttribute("title")) return false;
        const labelled = e.getAttribute("aria-label") || e.getAttribute("aria-labelledby") || ((e as HTMLInputElement).labels?.length ?? 0) > 0;
        const text = (e.textContent ?? "").trim() || e.querySelector("img[alt]:not([alt=''])");
        return !labelled && !text;
      })
      .map(e => `${e.tagName}.${e.className} title="${e.getAttribute("title")}"`),
  );
  expect(bad, `title-only names at ${state}`).toEqual([]);
}

/** 3.2.6: the shell's one help entry (search, run a command, open keyboard help) is in the same place on every route. */
export async function helpPlacement(page: Page, state: string) {
  const at = await page.evaluate(() => {
    const header = document.querySelector(".app-header");
    const trigger = header?.querySelector(".command-trigger");
    if (!header || !trigger) return null;
    const box = trigger.getBoundingClientRect();
    const bar = header.getBoundingClientRect();
    return {
      index: Array.from(header.children).indexOf(trigger),
      after: header.children[Array.from(header.children).indexOf(trigger) + 1]?.getAttribute("aria-label") ?? header.children[Array.from(header.children).indexOf(trigger) + 1]?.className,
      insideHeader: box.top >= bar.top && box.bottom <= bar.bottom,
    };
  });
  expect(at, `help entry in the shell header at ${state}`).toEqual({ index: 2, after: expect.any(String), insideHeader: true });
}

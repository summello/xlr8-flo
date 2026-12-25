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
  await expect.poll(() => measure(page).catch(() => "page is navigating"), { message: `focus obscured or hidden ${step}`, timeout: 1500, intervals: [50, 100, 200] }).toBeNull();
}

const measure = (page: Page) =>
  page.evaluate(() => {
    const el = document.activeElement as HTMLElement | null;
    // null is reserved for "a visible, unobscured focused control": a dropped focus is a failure, not a pass.
    if (!el || el === document.body || el === document.documentElement) return "keyboard focus dropped to the page body";
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) return `${el.tagName} has no box`;
    if (r.bottom <= 0 || r.top >= innerHeight || r.right <= 0 || r.left >= innerWidth) return `${el.tagName} outside viewport`;
    // The centre of the part in the viewport: a tall landmark (main) focused after a route change is mostly off screen.
    const x = (Math.max(r.left, 0) + Math.min(r.right, innerWidth)) / 2;
    const y = (Math.max(r.top, 0) + Math.min(r.bottom, innerHeight)) / 2;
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
export async function tabTo(page: Page, target: Locator, key = "Tab") {
  for (let i = 0; i < 120; i++) {
    await press(page, key);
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

/** Wait out every finite animation: a half-faded screen measures as low contrast. Infinite loops never finish. */
const settled = (page: Page) =>
  page.waitForFunction(() => !document.getAnimations().some(a => a.playState === "running" && a.effect?.getComputedTiming().iterations !== Infinity)); // until none is left: inherited colours fade level by level

/** Axe at WCAG 2.2 AA in the page's current state. */
export async function axe(page: Page, state: string) {
  // Measured at rest from the top: a link scrolled half under the sticky header is a scroll position, not a target-size defect (focus is covered by focusOk).
  await page.evaluate(() => window.scrollTo(0, 0));
  await settled(page);
  const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
  expect(
    violations.map(v => `${v.id}: ${v.nodes.map(n => JSON.stringify(n.target) + " " + (n.any[0]?.message ?? "")).join(" | ")}`),
    `axe violations at ${state}`,
  ).toEqual([]);
}

/** Interactive and text-bearing things in `main`, keyed so the same one can be found again after a resize. */
const inventory = (page: Page) =>
  page.evaluate(() => {
    const seen = new Map<string, number>();
    return Array.from(document.querySelectorAll<HTMLElement>("main h1, main h2, main button, main a[href], main input:not([type=hidden]), main select, main textarea, main [role=button], main [role=tab]"))
      .filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== "hidden" && !(e.closest("details:not([open])") && !e.closest("summary")); })
      .map(e => {
        const base = `${e.tagName}|${e.id || e.getAttribute("aria-label") || (e.textContent ?? "").trim().slice(0, 40)}`;
        const n = (seen.get(base) ?? 0) + 1;
        seen.set(base, n);
        return `${base}#${n}`;
      });
  });

/** Measured in the page: what is visible now, what overlaps, what is clipped on any edge. */
const layout = (page: Page, keys: string[]) =>
  page.evaluate(wanted => {
    const floating = (e: HTMLElement | null): boolean => { for (; e; e = e.parentElement) if (["fixed", "sticky"].includes(getComputedStyle(e).position)) return true; return false; };
    const seen = new Map<string, number>();
    const rows = Array.from(document.querySelectorAll<HTMLElement>("main h1, main h2, main button, main a[href], main input:not([type=hidden]), main select, main textarea, main [role=button], main [role=tab]")).map(e => {
      const base = `${e.tagName}|${e.id || e.getAttribute("aria-label") || (e.textContent ?? "").trim().slice(0, 40)}`;
      const n = (seen.get(base) ?? 0) + 1;
      seen.set(base, n);
      const r = e.getBoundingClientRect();
      const st = getComputedStyle(e);
      const icon = (e.textContent ?? "").trim() === "" ? e.querySelector("svg") : null; // an icon-only control is measured by its visible glyph: the 44px tap box of a help tip reaches over its label by design
      return { e, key: `${base}#${n}`, r: icon ? icon.getBoundingClientRect() : r, shown: r.width > 0 && r.height > 0 && st.visibility !== "hidden" && !(e.closest("details:not([open])") && !e.closest("summary")), fixed: st.position === "fixed", floats: floating(e) };
    });
    const lost = wanted.filter(k => !rows.some(x => x.key === k && x.shown));
    const interactive = rows.filter(x => x.shown && !/^H\d$/.test(x.e.tagName));
    const overlaps: string[] = [];
    const hit = (a: DOMRect, b: DOMRect) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 2 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 2;
    for (let a = 0; a < interactive.length; a++) for (let b = a + 1; b < interactive.length; b++) {
      const p = interactive[a]!, q = interactive[b]!;
      if (p.e.contains(q.e) || q.e.contains(p.e)) continue;
      // A sticky or fixed bar rides over scrolling content by design; focusOk proves it never hides the focused control.
      if (p.floats !== q.floats) continue;
      if (hit(p.r, q.r)) overlaps.push(`${p.key} over ${q.key}`);
    }
    // Rendered text (headings, labels, paragraphs, list and table cells): each text node's line boxes, outside controls
    // (a control's own text is part of the control). Compared with other text and with controls.
    const CONTROL = "button, a[href], input, select, textarea, [role=button], [role=tab]";
    const texts: { e: Element; label: string; r: DOMRect; floats: boolean }[] = [];
    const walker = document.createTreeWalker(document.querySelector("main") ?? document.body, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const e = n.parentElement;
      if (!e || !(n.nodeValue ?? "").trim() || e.closest(CONTROL) || getComputedStyle(e).visibility === "hidden") continue;
      const closed = e.closest("details:not([open])"); // a closed disclosure paints only its summary
      if (closed && !e.closest("summary")) continue;
      const range = document.createRange();
      range.selectNodeContents(n);
      for (const raw of Array.from(range.getClientRects())) {
        // What is painted: clipped by every ancestor that clips (visually-hidden text, collapsed panels, scrollers).
        let l = raw.left, t = raw.top, rt = raw.right, b = raw.bottom;
        for (let a: Element | null = e; a && a !== document.body; a = a.parentElement) {
          const st = getComputedStyle(a);
          if (st.overflowX === "visible" && st.overflowY === "visible") continue;
          const c = a.getBoundingClientRect();
          l = Math.max(l, c.left); t = Math.max(t, c.top); rt = Math.min(rt, c.right); b = Math.min(b, c.bottom);
        }
        if (rt - l > 2 && b - t > 2) texts.push({ e, label: `${e.tagName}|${(n.nodeValue ?? "").trim().slice(0, 30)}`, r: new DOMRect(l, t, rt - l, b - t), floats: floating(e) });
      }
    }
    for (let a = 0; a < texts.length; a++) {
      const p = texts[a]!;
      for (let b = a + 1; b < texts.length; b++) {
        const q = texts[b]!;
        if (p.e === q.e || p.floats !== q.floats) continue;
        if (hit(p.r, q.r)) overlaps.push(`text "${p.label}" over text "${q.label}"`);
      }
      for (const c of interactive) {
        if (c.floats !== p.floats || c.e.contains(p.e) || !hit(p.r, c.r)) continue;
        // A unit or symbol drawn inside a field's own box (an adornment) is intentional containment.
        const inside = /^(INPUT|SELECT|TEXTAREA)$/.test(c.e.tagName) && p.r.left >= c.r.left - 1 && p.r.right <= c.r.right + 1 && p.r.top >= c.r.top - 1 && p.r.bottom <= c.r.bottom + 1;
        if (!inside) overlaps.push(`text "${p.label}" over ${c.key}`);
      }
    }
    const clipped = rows.filter(x => x.shown && !x.fixed && (x.r.left < -1 || x.r.right > innerWidth + 1)).map(x => x.key);
    return { lost, overlaps, clipped, overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth };
  }, keys);

/** 1.4.10 at 320 px and 1.4.4 at 640 px (a 1280 px window at 200 %): what the path's main screen offers at full size is
 *  still there, visible, not overlapped and not clipped on either side, and the page does not scroll sideways. */
export async function reflow(page: Page, route?: string) {
  const size = page.viewportSize() ?? { width: 1280, height: 720 };
  await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
  const wanted = await inventory(page);
  expect(wanted.length, "the main screen offers controls to compare").toBeGreaterThan(0);
  for (const width of [640, 320]) {
    await page.setViewportSize({ width, height: 720 });
    if (route) await page.goto(route);
    await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
    const found = await layout(page, wanted);
    expect(found.overflow, `horizontal scroll at ${width}px`).toBeLessThanOrEqual(0);
    expect(found.lost, `controls or headings lost at ${width}px`).toEqual([]);
    expect(found.overlaps, `controls overlapping at ${width}px`).toEqual([]);
    expect(found.clipped, `content clipped at a side edge at ${width}px`).toEqual([]);
  }
  await page.setViewportSize(size);
}

/** What a person gets from the main screen: its text, and its tab order by name. */
const picture = (page: Page) =>
  page.evaluate(() => ({
    text: (document.querySelector("main")?.textContent ?? "").replace(/\s+/g, " ").trim(),
    order: Array.from(document.querySelectorAll<HTMLElement>("main button, main a[href], main input:not([type=hidden]), main select, main textarea, main [tabindex='0']"))
      .filter(e => e.getBoundingClientRect().width > 0)
      .map(e => `${e.tagName}|${e.id || e.getAttribute("aria-label") || (e.textContent ?? "").trim().slice(0, 40)}`),
  }));

/** P2 / A11Y-010: with reduced motion the main screen keeps the same content and order, and `still` remains operable. */
export async function reducedMotionSame(page: Page, still: Locator) {
  // The two pictures are taken a reload apart; a screen that prints the current time (the preferences preview) would
  // differ across a minute boundary. Freeze Date only: timers and animations keep running.
  await page.clock.setFixedTime(new Date("2026-12-12T12:00:00Z"));
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.reload();
  await expect(still).toBeVisible();
  await page.waitForLoadState("networkidle");
  await settled(page);
  const full = await picture(page);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.reload();
  await expect(still).toBeVisible();
  await page.waitForLoadState("networkidle");
  expect(await page.evaluate(() => matchMedia("(prefers-reduced-motion: reduce)").matches)).toBe(true);
  const reduced = await picture(page);
  const at = [...full.text].findIndex((c, k) => c !== reduced.text[k]);
  expect(at < 0 && full.text.length === reduced.text.length ? "" : `differs at ${at}: ${full.text.slice(Math.max(at - 30, 0), at + 40)} | ${reduced.text.slice(Math.max(at - 30, 0), at + 40)}`, "content under reduced motion").toBe("");
  expect(reduced.order, "order under reduced motion").toEqual(full.order);
  await expect(still).toBeEnabled();
  await page.emulateMedia({ reducedMotion: "no-preference" });
}

/** Text of every live region, to compare before and after an async step (A11Y-007). */
/** Text of every live region, one entry each (empty ones included, so indexes stay stable). */
export const liveList = (page: Page) =>
  page.evaluate(() => Array.from(document.querySelectorAll('[aria-live], [role="status"], [role="alert"]')).map(e => (e.textContent ?? "").trim()));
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

/** A11Y-007: run `action`, then the live regions must say something new (and, if given, what `expected` names). */
export async function announce(page: Page, action: () => Promise<unknown>, expected: string | RegExp) {
  if (!expected) throw new Error("announce needs the completion message it must hear");
  const want = typeof expected === "string" ? new RegExp(expected.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")) : expected;
  const hits = async () => (await liveList(page)).filter(t => want.test(t));
  const before = await hits();
  await action();
  
  // The expected message must be one this action added: a copy already present before, or any other region changing, proves nothing.
  await expect.poll(async () => {
    const left = [...before];
    return (await hits()).filter(t => { const k = left.indexOf(t); if (k < 0) return true; left.splice(k, 1); return false; });
  }, { message: `no live region newly announced ${want} (before: ${before.join(" | ").slice(0, 80)})` }).not.toEqual([]);
}

import { createHash } from "node:crypto";
import { appendFileSync, existsSync, mkdirSync } from "node:fs";

import AxeBuilder from "@axe-core/playwright";
import { test as base, type Page } from "playwright/test";

import { ALL_ROUTES, AUTH_PATHS, INVITE_PATTERN, pathPattern } from "../../src/routes/route-paths";

// Stands in for "@playwright/test" under playwright.review.config.ts. After each test it measures the
// screen the test ended on, once for each route and state. The first time a route is seen at rest it is
// also opened again, over the same stubs, as loading, empty, failed, partly failed and read-only.
export * from "playwright/test";

const out = process.env.REVIEW_OUT!;
const WIDTHS = [375, 768, 1024, 1440] as const;
const DERIVED = ["loading", "empty", "error", "partial", "read-only"] as const;
/** States the harness can fake but the server never sends. */
const NEVER: Record<string, string> = {
  "/sourcing/rfqs/:id/award|empty": "an award exists only over received bids",
  "/operator/graduation|empty": "the list of triggers is fixed",
  "/purchase-orders/:id/changes/:number|empty": "a change order always has its order",
};
const log = (file: string, row: unknown) => appendFileSync(`${out}/${file}`, `${JSON.stringify(row)}\n`);
/** One owner for each key across workers: mkdir is atomic. */
const claim = (key: string) => {
  const slug = createHash("sha1").update(key).digest("hex").slice(0, 10);
  try { mkdirSync(`${out}/seen-${slug}`); return slug; } catch { return null; }
};
const seenDerived = (route: string) => existsSync(`${out}/seen-${createHash("sha1").update(`${route}|derived`).digest("hex").slice(0, 10)}`);
const routeOf = (url: string) => {
  const path = new URL(url).pathname;
  return ALL_ROUTES.find((route) => route === path) ?? ALL_ROUTES.find((route) => pathPattern(route).test(path));
};

/** Runs in the page before its own code: answers its data requests as the state asks. */
function answerAs() {
  const mode = localStorage.getItem("review.state"), shell = localStorage.getItem("review.shell") ?? "^$";
  if (!mode) return;
  const real = window.fetch.bind(window);
  const paths: string[] = [];
  (window as unknown as { reviewPaths: string[] }).reviewPaths = paths;
  const primary = localStorage.getItem("review.primary");
  // A record screen's own record is never empty; only the lists around it are.
  const record = /[0-9a-f]{8}-/.test(primary ?? "") ? primary : null;
  const problem = () => new Response(JSON.stringify({ type: "about:blank", title: "Service unavailable", status: 503, detail: "The service is unavailable.", correlation_id: "review-1" }), { status: 503, headers: { "Content-Type": "application/problem+json" } });
  const emptied = (value: unknown): unknown => Array.isArray(value) ? [] : value !== null && typeof value === "object"
    ? Object.fromEntries(Object.entries(value).map(([key, inner]) => [key, Array.isArray(inner) ? [] : key === "total" ? 0 : key === "next_cursor" ? null : inner])) : value;
  window.fetch = async (input, init) => {
    const request = input instanceof Request ? input : null;
    const path = new URL(request?.url ?? String(input), location.href).pathname;
    if (mode === "read-only" && path === "/api/v1/auth/me") {
      const answer = await real(input, init);
      const me = await answer.json().catch(() => ({ identity_id: "33333333-3333-4333-8333-333333333333" })) as { organization?: object };
      return Response.json({ ...me, organization: { id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", demo: false, administrator: false, access_ended: false, ...me.organization, suspended: { read_only_until: "2026-12-31T00:00:00Z" } } });
    }
    // Whatever is asked before anybody presses anything is the screen's data, by GET or by POST.
    if (!path.startsWith("/api/") || new RegExp(shell).test(path)) return real(input, init);
    if (!paths.includes(path)) paths.push(path);
    if (mode === "loading") return new Promise<Response>(() => undefined);
    if (mode === "error" || (mode === "partial" && path !== primary)) return problem();
    const answer = await real(input, init);
    if (mode !== "empty" || path === record || !answer.ok || !answer.headers.get("content-type")?.includes("json")) return answer;
    return new Response(JSON.stringify(emptied(await answer.json())), { status: answer.status, headers: answer.headers });
  };
}

/** The screen has stopped changing. */
async function settled(page: Page) {
  let last = "", still = 0;
  for (let i = 0; i < 40 && still < 3; i++) {
    await page.waitForTimeout(200);
    const now = await page.evaluate(() => document.body.innerText).catch(() => "");
    still = now === last && now !== "" ? still + 1 : 0;
    last = now;
  }
  return last;
}

async function measure(page: Page, route: string, state: string, slug: string, spec: string) {
  for (const theme of ["light", "dark"] as const) {
    await page.evaluate((t) => { document.documentElement.dataset.theme = t; }, theme);
    for (const width of WIDTHS) {
      await page.setViewportSize({ width, height: 800 });
      await page.waitForTimeout(150);
      await page.evaluate(() => { for (const a of document.getAnimations()) if (a.effect?.getTiming().iterations !== Infinity) a.finish(); }).catch(() => undefined);
      const seen = await page.evaluate((w) => {
        const name = (e: Element) => `${e.tagName.toLowerCase()}.${String(e.getAttribute("class") ?? "").split(" ")[0]}:${(e.getAttribute("aria-label") ?? e.textContent ?? "").trim().slice(0, 30)}`;
        const over = document.documentElement.scrollWidth - w;
        const wide = over > 0 ? [...document.body.querySelectorAll("*")].filter((e) => e.getBoundingClientRect().right > w + 1).slice(0, 3).map(name) : [];
        const small = w < 1024 ? [...document.querySelectorAll("button,input:not([type=hidden]),select,textarea,summary,[role=tab]")].filter((e) => {
          const r = e.getBoundingClientRect(), box = (e.closest("label") ?? e).getBoundingClientRect();
          return r.width > 2 && r.height > 2 && (Math.max(r.height, box.height) < 43.5 || Math.max(r.width, box.width) < 43.5);
        }).map(name) : [];
        return { over, wide, small };
      }, width);
      const axe = (await new AxeBuilder({ page }).analyze()).violations.map((v) => `${v.id}: ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" , ")}`);
      await page.screenshot({ path: `${out}/${slug}-${theme}-${width}.jpg`, type: "jpeg", quality: 45 });
      log("cells.jsonl", { route, state, slug, theme, width, ...seen, axe, spec });
    }
  }
}

/** What the screen shows now. A screen that says it could not load is not at rest. */
const stateOf = (page: Page) => page.evaluate(() => {
  const open = document.querySelector("[role=dialog],[role=alertdialog]");
  if (open) return `dialog: ${open.querySelector("h1,h2")?.textContent ?? open.getAttribute("aria-label") ?? "?"}`;
  if ([...document.querySelectorAll("[role=alert]")].some((alert) => alert.textContent && alert.checkVisibility()) || /could not (reach|load|be loaded)|\bfailed\. /i.test(document.querySelector("main")?.textContent ?? "")) return "alert";
  return document.querySelector("[aria-busy=true],[class*=skeleton]") ? "busy" : "normal";
});

/** Opens a route at rest over the test's stubs, then in each derived state. */
async function derive(page: Page, goto: Page["goto"], url: string, spec: string) {
  let route = routeOf(url);
  if (!route || route.startsWith("/_dev/") || seenDerived(route === INVITE_PATTERN ? "/invite" : route)) return;
  const shell = AUTH_PATHS.includes(route) ? "^$" : "^/api/v1/(auth/(me|sessions|csrf|organizations)$|me/(?!preferences|notification)|notifications/unread|feature-flags|help)" + (route === "/notifications" ? "" : "|^/api/v1/notifications$");
  const open = async (mode: string, primary = "") => {
    await page.evaluate(([m, p, own]) => { localStorage.setItem("review.state", m!); localStorage.setItem("review.primary", p!); localStorage.setItem("review.shell", own!); }, [mode, primary, shell]);
    await goto(url);
    return settled(page);
  };
  const absent = (state: string, why: string) => log("absent.jsonl", { route, state, why });
  const rest = await open("rest");
  if (route === INVITE_PATTERN) route = "/invite"; // The screen takes the token out of its address.
  if (routeOf(page.url()) !== route) return absent("all", `opened directly it goes to ${routeOf(page.url())}`);
  // Stubs that leave the screen failed or without data say nothing about its states: a later test may.
  if (await stateOf(page) !== "normal") return;
  const normal = claim(`${route}|normal`);
  const paths = await page.evaluate(() => (window as unknown as { reviewPaths: string[] }).reviewPaths);
  if (normal) await measure(page, route, "normal", normal, spec);
  if (paths.length === 0) return absent("all", "asks for no data");
  if (!claim(`${route}|derived`)) return;
  const last = new URL(page.url()).pathname.split("/").filter((part) => part.length > 20);
  const primary = [...paths].sort((a, b) => a.length - b.length).find((path) => last.length > 0 && last.every((id) => path.includes(id))) ?? paths.find((path) => path === `/api/v1${route}`) ?? paths[0]!;
  log("paths.jsonl", { route, primary, paths });
  for (const mode of DERIVED) {
    const never = NEVER[`${route}|${mode}`];
    if (never) { absent(mode, never); continue; }
    if (mode === "partial" && paths.length < 2) { absent(mode, "one data request"); continue; }
    const text = await open(mode, primary);
    if (routeOf(page.url()) !== route) { absent(mode, `goes to ${routeOf(page.url())}`); continue; }
    if (text === rest) { absent(mode, "the screen is the same"); continue; }
    await measure(page, route, mode, claim(`${route}|as ${mode}`)!, spec);
  }
}

export const test = base.extend({
  page: async ({ page }, run, info) => {
    let opened = "";
    const goto = page.goto.bind(page);
    page.goto = (url, options) => { opened = url; return goto(url, options); };
    await run(page);
    if (page.isClosed() || !page.url().startsWith("http") || info.errors.length > 0) return;
    info.setTimeout(info.timeout + 900_000);
    const spec = info.titlePath.slice(0, 2).join(" > "), ended = page.url(), route = routeOf(ended);
    try {
      if (route && !route.startsWith("/_dev/")) {
        const state = await stateOf(page);
        const slug = claim(`${route}|${state}`);
        if (slug) await measure(page, route, state, slug, spec);
      }
      await page.addInitScript(answerAs);
      // The address the test opened (it may hold a token the screen has since removed), and the one it ended on.
      for (const url of new Set([new URL(opened, ended).href, ended])) await derive(page, goto, url, spec);
    } catch (error) {
      log("errors.jsonl", { route, spec, error: String(error).slice(0, 300) });
    }
  },
});

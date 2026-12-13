import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { keyboardFocus } from "../tests/e2e/helpers";

// E20-S06: the operator graduation dashboard against a stubbed API. Figures, actions and costs are
// deliberately unlike the plan's, so a string typed into the web app cannot satisfy these.
const URL = "/operator/graduation";
const API = "**/api/v1/operator/graduation";

type Row = Record<string, unknown> & { id: string };

const row = (id: string, label: string, extra: Record<string, unknown> = {}): Row => ({
  id,
  label,
  current: "120000000",
  trigger_text: `limit of ${id}`,
  unit: "bytes",
  share_percent: "30.00",
  step: 0,
  status: "within_limit",
  reason: null,
  owner: `owner of ${id}`,
  action: `action for ${id}`,
  cost: `cost of ${id}`,
  measured_at: "2026-12-13T06:00:00Z",
  stale: false,
  ...extra,
});

const unmeasured = { current: null, unit: null, share_percent: null, step: null, status: "not_measured", measured_at: null };

const rows = [
  row("neon_storage", "Neon storage"),
  row("neon_compute", "Neon compute", { current: "192600", unit: "seconds", share_percent: "66.87", step: 60, status: "watch" }),
  row("cloud_run_requests", "Cloud Run requests", { current: "1300000", unit: "requests", share_percent: "81.25", step: 80, status: "warning" }),
  row("cold_start_complaints", "Cold start complaints", { ...unmeasured, reason: "Recorded when a customer reports it." }),
  row("r2_storage", "R2 storage", { current: "7300000000", share_percent: "91.25", step: 90, status: "act_now", stale: true, reason: "Last reading failed." }),
  row("email_sends", "Email", { current: "112", unit: "emails", share_percent: "140.00", step: 100, status: "trigger_met" }),
  row("ci_minutes", "CI minutes", { ...unmeasured, reason: "Unmetered." }),
  row("artifact_registry", "Artifact Registry"),
  row("security_requirements", "Security", { ...unmeasured, reason: "Recorded when a customer asks for it." }),
];

function body(triggers: Row[] = rows) {
  const steps = triggers.flatMap((r) => (typeof r.step === "number" ? [r.step] : []));
  return {
    generated_at: "2026-12-13T06:05:00Z",
    customers: { current: null, target: 10, reason: "Billing is not connected yet." },
    mau: { current: 41, target: 200, reason: null, window_days: 30 },
    summary: { worst_step: Math.max(0, ...steps), needing_action: steps.filter((s) => s >= 80).length, measured: steps.length, not_measured: triggers.length - steps.length },
    triggers,
  };
}

const problem = (status: number) => ({ status, contentType: "application/problem+json", body: JSON.stringify({ type: "about:blank", title: "x", status, correlation_id: "ref-123" }) });

async function stub(page: Page, answer: () => { status: number; body?: unknown }) {
  const seen = { reads: 0, logouts: 0 };
  await page.route("**/api/v1/auth/sessions", (route) => route.fulfill({ status: 200, contentType: "application/json", body: "[]" }));
  await page.route("**/api/v1/auth/logout", (route) => {
    seen.logouts += 1;
    return route.fulfill({ status: 204 });
  });
  await page.route(API, (route) => {
    seen.reads += 1;
    const { status, body: read } = answer();
    return route.fulfill(status === 200 ? { status, contentType: "application/json", body: JSON.stringify(read) } : problem(status));
  });
  return seen;
}

const open = async (page: Page, triggers?: Row[]) => {
  const seen = await stub(page, () => ({ status: 200, body: body(triggers) }));
  await page.goto(URL);
  await expect(page.locator(".grad-table")).toBeVisible();
  return seen;
};

const axe = async (page: Page) => expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
const summary = (page: Page) => page.getByRole("region", { name: "Triggers needing attention" });
const tableRow = (page: Page, label: string) => page.getByRole("row").filter({ has: page.getByRole("rowheader", { name: label, exact: true }) });

test("cards, table and words, with no tenant navigation", async ({ page }) => {
  await open(page);
  await expect(page.getByRole("heading", { level: 1, name: "Graduation Triggers" })).toBeVisible();
  await expect(page.getByRole("navigation")).toHaveCount(0);
  const card = (name: string) => page.getByRole("region", { name, exact: true });
  await expect(card("Paying customers")).toContainText("Not measured");
  await expect(card("Paying customers")).toContainText("Billing is not connected yet.");
  await expect(card("Monthly active users")).toContainText("41 of 200");
  await expect(card("Monthly active users")).toContainText("Rolling 30 days");
  await expect(card("Triggers needing action").locator(".grad-card-value")).toHaveText("3");

  await expect(page.locator(".grad-table caption")).toHaveText("Each graduation trigger with its current value, limit, share used, status, owner, agreed action and cost.");
  await expect(page.getByRole("columnheader")).toHaveText(["Trigger", "Now", "Limit", "Share Used", "Status", "Owner", "Agreed Action", "Cost"]);
  await expect(page.locator('.grad-table thead th[scope="col"]')).toHaveCount(8);
  await expect(page.locator('.grad-table tbody th[scope="row"]')).toHaveCount(9);
  await expect(page.getByRole("rowheader")).toHaveText(rows.map((r) => r.label as string));
  const email = tableRow(page, "Email");
  await expect(email.getByRole("cell")).toHaveText(["112 per day", "limit of email_sends", "140%", "Trigger met", "owner of email_sends", "action for email_sends", "cost of email_sends"]);
  await expect(email.locator(".grad-bar")).toHaveAttribute("aria-hidden", "true");
  await expect(page.locator(".grad-bar:not([aria-hidden='true'])")).toHaveCount(0);
  const widths = await email.locator(".grad-fill").evaluate((fill) => [fill.getBoundingClientRect().width, fill.parentElement!.getBoundingClientRect().width]);
  expect(widths[0]).toBeCloseTo(widths[1]!, 0); // clamped to the track
  await expect(tableRow(page, "Neon compute")).toContainText("53.5 h");
  await expect(tableRow(page, "Cloud Run requests")).toContainText("1,300,000");
  await expect(tableRow(page, "R2 storage")).toContainText("7.3 GB");
  await expect(tableRow(page, "R2 storage")).toContainText("Last measured");
  await expect(tableRow(page, "Neon storage")).toContainText("120 MB");

  // every status is an icon plus its word, never colour alone
  for (const [label, word] of [["Neon storage", "Within limit"], ["Neon compute", "Watch"], ["Cloud Run requests", "Warning"], ["R2 storage", "Act now"], ["Email", "Trigger met"], ["CI minutes", "Not measured"]]) {
    const status = tableRow(page, label!).locator(".sig");
    await expect(status).toContainText(word!);
    await expect(status.locator("svg")).toHaveCount(1);
  }
});

test("an unmeasured figure says why and is never zero", async ({ page }) => {
  await open(page);
  const ci = tableRow(page, "CI minutes");
  await expect(ci.getByRole("cell")).toHaveText(["—", "limit of ci_minutes", "—", "Not measuredUnmetered.", "owner of ci_minutes", "action for ci_minutes", "cost of ci_minutes"]);
  await expect(ci.locator(".grad-bar")).toHaveCount(0);
  await expect(page.getByText("3 figures are not measured. Their reasons are shown in each row.")).toBeVisible();
});

for (const [name, triggers, expected] of [
  ["nothing at Warning: no summary", [rows[0]!, rows[1]!], null],
  ["one at 80: the count, warning tone", [rows[0]!, rows[2]!], { tone: "is-warning", text: ["1 graduation trigger needs attention."] }],
  ["one at 100: danger tone", [rows[2]!, rows[5]!], { tone: "is-danger", text: ["A graduation trigger has been met.", "2 graduation triggers need attention."] }],
] as const) {
  test(`summary, ${name}`, async ({ page }) => {
    await open(page, [...triggers]);
    if (!expected) return expect(summary(page)).toHaveCount(0);
    await expect(summary(page)).toHaveClass(new RegExp(expected.tone));
    for (const text of expected.text) await expect(summary(page)).toContainText(text);
    await expect(summary(page).locator("svg")).toHaveCount(1);
  });
}

test("a caller who is not the operator sees the ordinary not-found view", async ({ page }) => {
  await stub(page, () => ({ status: 404 }));
  await page.goto(URL);
  await expect(page.getByRole("heading", { name: "We could not find that page" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Sign out" })).toHaveCount(0);
  await expect(page.getByText("Graduation Triggers")).toHaveCount(0);
});

test("loading, then an error that Try Again recovers from", async ({ page }) => {
  let status = 503;
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  await stub(page, () => ({ status, body: body() }));
  await page.route(API, async (route) => {
    await held;
    await route.fallback();
  });
  await page.goto(URL);
  await expect(page.getByRole("status", { name: "Loading graduation figures" })).toBeVisible();
  await axe(page);
  release();
  const alert = page.getByRole("alert");
  await expect(alert).toContainText("Graduation figures could not be loaded. Nothing was changed. Try again.");
  await expect(alert).toContainText("ref-123");
  await axe(page);
  status = 200;
  await page.getByRole("button", { name: "Try Again" }).click();
  await expect(page.getByRole("button", { name: "Refresh" })).toBeFocused();
  await expect(page.locator(".grad-table")).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("no polling: one read until Refresh, by keyboard, with focus kept and an announcement", async ({ page }) => {
  await page.clock.install();
  const seen = await open(page);
  await page.clock.runFor("30:00");
  expect(seen.reads).toBe(1);
  const refresh = page.getByRole("button", { name: "Refresh" });
  await keyboardFocus(page, refresh);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("status").filter({ hasText: "Figures updated." })).toHaveCount(1);
  await expect(refresh).toBeFocused();
  expect(seen.reads).toBe(2);
  await page.clock.runFor("30:00");
  expect(seen.reads).toBe(2);
});

test("Sign out ends the session", async ({ page }) => {
  const seen = await open(page);
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/sign-in/);
  expect(seen.logouts).toBe(1);
});

for (const theme of ["light", "dark"] as const) {
  test(`${theme}: axe, and 3:1 for bar fills and status icons`, async ({ page }) => {
    await page.addInitScript((value) => localStorage.setItem("xlr8flo.theme", value), theme);
    await open(page);
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    await axe(page);
    const ratios = await page.evaluate(() => {
      // tokens mix hex and oklch: let the browser turn any of them into sRGB bytes
      const paint = document.createElement("canvas").getContext("2d", { willReadFrequently: true })!;
      const luminance = (css: string) => {
        paint.fillStyle = css;
        paint.fillRect(0, 0, 1, 1);
        const [r, g, b] = [...paint.getImageData(0, 0, 1, 1).data].slice(0, 3).map((v) => {
          const c = v / 255;
          return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
        });
        return 0.2126 * r! + 0.7152 * g! + 0.0722 * b!;
      };
      const ratio = (a: string, b: string) => {
        const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
        return (hi! + 0.05) / (lo! + 0.05);
      };
      const bg = (el: Element) => getComputedStyle(el).backgroundColor;
      const fg = (el: Element) => getComputedStyle(el).color;
      const summaryBox = document.querySelector(".grad-summary")!;
      const table = document.querySelector(".grad-table")!;
      return [
        ...[...document.querySelectorAll(".grad-fill")].map((fill) => ratio(bg(fill), bg(fill.parentElement!))),
        ...[...document.querySelectorAll(".grad-table .sig svg")].map((icon) => ratio(fg(icon), bg(table))),
        ratio(fg(summaryBox.querySelector("svg")!), bg(summaryBox)),
      ];
    });
    expect(ratios.length).toBeGreaterThan(10);
    for (const value of ratios) expect(value).toBeGreaterThanOrEqual(3);
  });

  test(`${theme}: at 375px rows stack, every cell is labelled and nothing scrolls sideways`, async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await page.addInitScript((value) => localStorage.setItem("xlr8flo.theme", value), theme);
    await open(page);
    const cells = await page.locator(".grad-table tbody :is(th, td)").evaluateAll((all) =>
      all.map((cell) => ({ label: getComputedStyle(cell, "::before").content, left: cell.getBoundingClientRect().left })),
    );
    expect(cells).toHaveLength(72);
    for (const cell of cells) expect(cell.label).toMatch(/^"(Trigger|Now|Limit|Share Used|Status|Owner|Agreed Action|Cost)"$/);
    expect(new Set(cells.map((cell) => cell.left)).size).toBe(1);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);
    await axe(page);
  });
}

test("no sideways scroll at 768, 1024 and 1440, and 44px buttons below 1024", async ({ page }) => {
  await open(page);
  for (const width of [768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth), `${width}px`).toBe(0);
  }
  await page.setViewportSize({ width: 768, height: 900 });
  for (const name of ["Refresh", "Sign out"]) {
    expect((await page.getByRole("button", { name }).boundingBox())!.height).toBeGreaterThanOrEqual(43.99);
  }
});

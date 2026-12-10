import { expect, test, type Page } from "@playwright/test";
import { stubDashboard } from "../../e2e/dashboard-fixture";
import { activate, axe, focusOk, press, reflow, tabTo, THEMES, typeInto, useTheme } from "./helpers";

// Many keyboard steps, each with an axe pass in a theme: well past the 30 s CI default.
test.setTimeout(180_000);

// Path 1: sign in, MFA, organization choice. Keyboard only; the API is mocked.
type State = "signin" | "mfa" | "org" | "verified";
const orgA = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
async function stubAuth(page: Page) {
  let state: State = "signin";
  await page.route("**/api/v1/auth/**", async route => {
    const path = new URL(route.request().url()).pathname;
    const headers = { "Set-Cookie": "flo_csrf=test-csrf; Path=/; SameSite=Lax", "Content-Type": "application/json" };
    const problem = (status: number, type: string) => JSON.stringify({ correlation_id: "fixture", status, type });
    if (path.endsWith("/sessions") && route.request().method() === "GET") {
      if (state === "verified") return route.fulfill({ status: 200, headers, body: "[]" });
      if (state === "signin") return route.fulfill({ status: 401, headers, body: problem(401, "/unauthorized") });
      return route.fulfill({
        status: 403,
        headers: { ...headers, "WWW-Authenticate": state === "mfa" ? "mfa" : "org-select" },
        body: problem(403, state === "mfa" ? "/mfa-verification-required" : "/organization-selection-required"),
      });
    }
    if (path.endsWith("/login")) state = "mfa";
    if (path.endsWith("/mfa/verify")) state = "org";
    if (path.endsWith("/organizations")) return route.fulfill({ status: 200, headers, body: JSON.stringify({ current_org_id: null, items: [{ org_id: orgA, name: "Northwind Capital", tenant_label: "EMEA", last_used_at: null }] }) });
    if (path.endsWith("/organization")) state = "verified";
    return route.fulfill({ status: 204, headers: { "Set-Cookie": headers["Set-Cookie"] } });
  });
}

for (const theme of THEMES) {
  test(`path 1 sign in, MFA and organization choice by keyboard only (${theme})`, async ({ page }) => {
    await useTheme(page, theme);
    await stubDashboard(page);
    await stubAuth(page);
    await page.goto("/sign-in");
    await expect(page.getByRole("heading", { name: "Sign In", level: 1 })).toBeFocused();
    await axe(page, "sign-in");
    await reflow(page);

    // 3.3.8 / A11Y-012: paste is allowed and the fields declare their purpose.
    const email = page.getByLabel("Email", { exact: true });
    const password = page.getByLabel("Password", { exact: true });
    await expect(email).toHaveAttribute("autocomplete", "username");
    await expect(password).toHaveAttribute("autocomplete", "current-password");

    // An empty submit: the error summary takes focus.
    await activate(page, page.getByRole("button", { name: "Sign in", exact: true }));
    await expect(page.getByRole("alert")).toBeFocused();
    await axe(page, "sign-in error summary");
    await activate(page, page.getByRole("link", { name: "Enter your email address." }));
    await expect(email).toBeFocused();
    await page.keyboard.type("person@example.test");
    await typeInto(page, password, "correct-password");
    await press(page, "Enter");

    // MFA
    await expect(page.getByLabel("Verification code")).toBeFocused();
    await axe(page, "mfa");
    await page.keyboard.type("123456");
    await press(page, "Tab");
    await press(page, "Enter");

    // Organization
    const chooser = page.getByRole("group", { name: "Your organizations" });
    await expect(chooser).toBeVisible();
    await axe(page, "organization chooser");
    await tabTo(page, chooser.getByRole("button").first());
    await press(page, "Enter");
    await expect(page).toHaveURL(/\/$/);
    await expect(page.locator(".app-shell")).toBeVisible();
    await axe(page, "home after sign in");
  });
}

test("path 1 sign-in reduced motion keeps content and order", async ({ page }) => {
  await stubAuth(page);
  const order = async () => page.locator(".auth-main").getByRole("textbox").evaluateAll(n => n.map(e => e.id));
  await page.goto("/sign-in");
  const full = await order();
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/sign-in");
  expect(await order()).toEqual(full);
  await expect(page.getByRole("button", { name: "Sign in", exact: true })).toBeVisible();
});

import { expect, test, type Page } from "@playwright/test";
import { stubDashboard } from "../../e2e/dashboard-fixture";
import { activate, announce, axe, press, reducedMotionSame, reflow, tabTo, THEMES, typeInto, useTheme } from "./helpers";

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
    await expect(page).toHaveTitle("Sign In");
    await axe(page, "sign-in");
    await reflow(page);
    await reducedMotionSame(page, page.getByRole("button", { name: "Sign in", exact: true }));

    // 3.3.8 / A11Y-012: paste is allowed and the fields declare their purpose.
    const email = page.getByLabel("Email", { exact: true });
    const password = page.getByLabel("Password", { exact: true });
    await expect(email).toHaveAttribute("autocomplete", "username");
    await expect(password).toHaveAttribute("autocomplete", "current-password");

    // An empty submit: the error summary takes focus.
    await announce(page, () => activate(page, page.getByRole("button", { name: "Sign in", exact: true })), "Fix 2 things");
    await expect(page.getByRole("alert")).toBeFocused();
    await axe(page, "sign-in error summary");
    await activate(page, page.getByRole("link", { name: "Enter your email address." }));
    await expect(email).toBeFocused();
    await page.keyboard.type("person@example.test");
    await typeInto(page, password, "correct-password");
    await announce(page, () => press(page, "Enter"), "Two-Step Verification");

    // MFA
    await expect(page.getByLabel("Verification code")).toBeFocused();
    await expect(page).toHaveTitle("Two-Step Verification");
    await axe(page, "mfa");
    await page.keyboard.type("123456");
    await press(page, "Tab");
    await announce(page, () => press(page, "Enter"), "Choose an Organization");

    // Organization
    const chooser = page.getByRole("group", { name: "Your organizations" });
    await expect(chooser).toBeVisible();
    await expect(page).toHaveTitle("Choose an Organization");
    await axe(page, "organization chooser");
    await tabTo(page, chooser.getByRole("button").first());
    await press(page, "Enter"); // a full page load: the new document's title and focus are the announcement, not a live region
    await expect(page).toHaveURL(/\/$/);
    await expect(page.locator(".app-shell")).toBeVisible();
    await axe(page, "home after sign in");
  });
}

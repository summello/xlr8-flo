import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { stubApprovals } from "./approvals-fixture";
import { keyboardFocus } from "./helpers";
import { stubPreferences } from "./preferences-fixture";
import { PASSWORD, stubTrial, TOKEN, TRIAL, type Answer } from "./trial-fixture";

const field = (page: Page, name: string) => page.locator(`#${name}`);
const h1 = (page: Page, name: string) => page.getByRole("heading", { name, level: 1 });
const alert = (page: Page) => page.getByRole("alert");
const press = (page: Page, name: string) => page.getByRole("button", { name, exact: true }).click();
const GOOGLE_BUTTON = "Continue with Google";

async function fillSignUp(page: Page, email = "ada@example.test") {
  await field(page, "full_name").fill("Ada Fixture");
  await field(page, "company").fill("Fixture Capital");
  await field(page, "email").fill(email);
}
async function openVerify(page: Page) {
  await page.goto(`/verify?token=${TOKEN}`);
  await expect(h1(page, "Finish Setting Up")).toBeFocused();
}
async function fillVerify(page: Page) {
  await field(page, "password").fill(PASSWORD);
  await field(page, "accept_terms").check();
}
async function finishEnrolment(page: Page) {
  await field(page, "code").fill("123456");
  await press(page, "Turn on and continue");
  await page.getByRole("checkbox").check();
  await press(page, "Continue to XLR8 FLO");
  await expect(h1(page, "Home")).toBeVisible();
}

test("email path: form, check your email, link, sign in, enrolment, Home", async ({ page }) => {
  const { sent } = await stubTrial(page);
  await page.goto("/sign-up");
  await expect(page.getByText("Free for 30 days, with 3 users, 10 projects and 100 MB of files.")).toBeVisible();
  await expect(page.getByText("another 30. If you do not continue")).toBeVisible();
  await expect(page.locator("input[type=password]")).toHaveCount(0);
  await fillSignUp(page);
  await press(page, "Create account");
  await expect(h1(page, "Check Your Email")).toBeFocused();
  await expect(page.getByText("If ada@example.test can create an account")).toBeVisible();
  await press(page, "Resend link");
  await expect(page.getByRole("status")).toContainText("A new link is on its way.");
  await expect(page.getByRole("button", { name: "Resend link" })).toBeDisabled();
  await openVerify(page);
  await expect(page).toHaveURL(/\/verify$/);
  await fillVerify(page);
  await press(page, "Confirm email");
  await expect(h1(page, "Email Confirmed")).toBeFocused();
  await press(page, "Go to sign in");
  await field(page, "email").fill("ada@example.test");
  await field(page, "password").fill(PASSWORD);
  await press(page, "Sign in");
  await expect(h1(page, "Secure Your Account")).toBeVisible();
  await field(page, "password").fill(PASSWORD);
  await press(page, "Continue");
  await finishEnrolment(page);
  expect(sent.find((s) => s.key === "POST /signup")!.body).toEqual({ full_name: "Ada Fixture", company: "Fixture Capital", email: "ada@example.test" });
  expect(sent.find((s) => s.key === "POST /signup/verify")!.body).toEqual({ token: TOKEN, password: PASSWORD, accept_terms: true });
});

test("Google path: button, company, enrolment without a password, Home", async ({ page }) => {
  const google: string[] = [];
  page.on("request", (r) => { if (/(^|\.)(google|gstatic|googleapis|googleusercontent)\.com$/.test(new URL(r.url()).hostname)) google.push(r.url()); });
  // The production CSP stops a stray request before it is seen as one, so its refusals are read too.
  await page.addInitScript(() => {
    const refused: string[] = [];
    Object.assign(window, { refused });
    document.addEventListener("securitypolicyviolation", (e) => refused.push(e.blockedURI));
  });
  const { sent } = await stubTrial(page);
  await page.goto("/sign-up");
  await expect(page.getByRole("button", { name: GOOGLE_BUTTON })).toBeVisible();
  // A violation is reported a task after the element that caused it: give a stray one time to show.
  await page.waitForTimeout(1000);
  expect([...google, ...(await page.evaluate(() => (window as unknown as { refused: string[] }).refused))]).toEqual([]);
  await press(page, GOOGLE_BUTTON);
  await expect(h1(page, "Name Your Company")).toBeFocused();
  expect(sent.find((s) => s.key === "POST /auth/google/start")!.body).toEqual({ purpose: "trial" });
  await expect(page.getByText("ada@example.test")).toBeVisible();
  await field(page, "company").fill("Fixture Capital");
  await field(page, "accept_terms").check();
  await press(page, "Start 30-day trial");
  await expect(h1(page, "Secure Your Account")).toBeVisible();
  await expect(field(page, "password")).toHaveCount(0);
  await press(page, "Set up two-step verification");
  await finishEnrolment(page);
  expect(sent.find((s) => s.key === "POST /signup/google")!.body).toEqual({ company: "Fixture Capital", accept_terms: true });
  expect(sent.find((s) => s.key === "POST /auth/mfa/enroll")!.body).toEqual({});
});

test("back from Google's page, a page the browser kept has a working button", async ({ page }) => {
  await stubTrial(page);
  // Stay on the page, as the browser's back/forward cache would restore it. Playwright turns that cache off.
  await page.route("https://accounts.google.com/**", (r) => r.fulfill({ status: 204 }));
  await page.goto("/sign-in");
  await press(page, GOOGLE_BUTTON);
  await expect(page.getByRole("button", { name: "Opening Google" })).toBeDisabled();
  await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })));
  await expect(page.getByRole("button", { name: GOOGLE_BUTTON })).toBeEnabled();
});

test("an old Google sign-in on enrolment signs out, then offers Google again", async ({ page }) => {
  const { sent } = await stubTrial(page, { access: "enroll", google: { has_password: false }, answers: { "POST /auth/mfa/enroll": { status: 401 } } });
  await page.goto("/sign-in/mfa/enroll");
  await press(page, "Set up two-step verification");
  await expect(alert(page)).toContainText("Sign in with Google again to continue");
  await expect(alert(page)).toContainText("10 minutes");
  await press(page, "Sign in with Google again");
  await expect(h1(page, "Sign In")).toBeVisible();
  expect(sent.map((s) => s.key)).toContain("POST /auth/logout");
});

test("enrolment without a password that fails does not speak of a password", async ({ page }) => {
  await stubTrial(page, { access: "enroll", google: { has_password: false }, answers: { "POST /auth/mfa/enroll": { status: 500 } } });
  await page.goto("/sign-in/mfa/enroll");
  await press(page, "Set up two-step verification");
  await expect(alert(page)).toContainText("We could not start two-step verification");
  await expect(alert(page)).not.toContainText("password");
});

test("enrolment asks for the password when the field cannot be read", async ({ page }) => {
  await stubTrial(page, { access: "enroll", answers: { "GET /auth/google": { status: 500 } } });
  await page.goto("/sign-in/mfa/enroll");
  await expect(field(page, "password")).toBeVisible();
});

const EXPIRED = "Your Google sign-in took too long";
for (const [value, title] of [
  ["cancelled", "You left Google before finishing"], ["expired", EXPIRED], ["failed", EXPIRED],
  ["down", "We could not reach Google"], ["address", "We need to verify this email ourselves"],
] as const) {
  test(`sign up: back from Google with ${value}, typed input kept`, async ({ page }) => {
    await stubTrial(page, { returnTo: `/sign-up?google=${value}` });
    await page.goto("/sign-up");
    await fillSignUp(page);
    await press(page, GOOGLE_BUTTON);
    await expect(alert(page)).toContainText(title);
    await expect(alert(page)).toBeFocused();
    await expect(page).toHaveURL(/\/sign-up$/);
    await expect(field(page, "full_name")).toHaveValue("Ada Fixture");
    await expect(field(page, "company")).toHaveValue("Fixture Capital");
    await expect(field(page, "email")).toHaveValue("ada@example.test");
    expect(await page.evaluate(() => sessionStorage.length)).toBe(0);
    await expect(alert(page).getByText("Email filled in.")).toHaveCount(value === "address" ? 1 : 0);
  });
}

for (const [value, title] of [
  ["password", "This email already has an account"], ["trial_used", "You have already had a trial"],
  ["no_account", "No account uses this Google address"], ["failed", "Google sign-in did not finish"], ["trial_ready", "Your trial is ready"],
] as const) {
  test(`sign in: ${value}`, async ({ page }) => {
    await stubTrial(page);
    await page.goto(`/sign-in?google=${value}&return=%2Fbudget`);
    await expect(alert(page)).toContainText(title);
    await expect(alert(page)).toBeFocused();
    await expect(page).toHaveURL(/\/sign-in\?return=%2Fbudget$/);
    await expect(field(page, "password")).toHaveValue("");
  });
}

test("an unknown value shows nothing", async ({ page }) => {
  await stubTrial(page);
  for (const url of ["/sign-in?google=toString", "/sign-up?google=nope"]) {
    await page.goto(url);
    await expect(page.getByRole("button", { name: GOOGLE_BUTTON })).toBeVisible();
    await expect(alert(page)).toHaveCount(0);
  }
});

const LIMIT: Answer = { status: 401, headers: { "Retry-After": "900" } };
for (const [path, tail] of [["/sign-up", "Try again in 15 minutes, or use your work email."], ["/sign-in", "Try again in 15 minutes, or use your work email."]] as const) {
  test(`${path}: Google start limited, switched off and unreachable`, async ({ page }) => {
    const { state } = await stubTrial(page, { answers: { "POST /auth/google/start": LIMIT } });
    await page.goto(path);
    if (path === "/sign-up") await fillSignUp(page);
    else await field(page, "email").fill("ada@example.test");
    await press(page, GOOGLE_BUTTON);
    await expect(alert(page)).toContainText("Too many tries with Google");
    await expect(alert(page)).toContainText(tail);
    await expect(field(page, "email")).toHaveValue("ada@example.test");
    state.answers["POST /auth/google/start"] = "abort";
    await press(page, GOOGLE_BUTTON);
    await expect(alert(page)).toContainText("We could not reach the server");
    state.answers["POST /auth/google/start"] = { status: 404 };
    await press(page, GOOGLE_BUTTON);
    await expect(page.getByText("Google sign-in is off. Use your work email.")).toBeVisible();
    await expect(page.getByRole("button", { name: GOOGLE_BUTTON })).toHaveCount(0);
    await expect(page.getByText("or use your work email", { exact: true })).toHaveCount(0);
  });
}

test("sign up: every answer of the form keeps what was typed", async ({ page }) => {
  const { state } = await stubTrial(page);
  await page.goto("/sign-up");
  await press(page, "Create account");
  await expect(alert(page)).toContainText("Fix 3 things to continue");
  await expect(alert(page)).toBeFocused();
  await alert(page).getByRole("link", { name: "Enter a valid work email." }).press("Enter");
  await expect(field(page, "email")).toBeFocused();
  await fillSignUp(page);
  const cases: [Answer, string][] = [
    [{ status: 422, body: { errors: [{ field: "email", message: "Use your work email. We cannot create accounts for this email provider." }] } }, "We cannot create accounts"],
    [{ status: 429, headers: { "Retry-After": "61" } }, "Everything you entered is kept. Try again in 2 minutes."],
    [{ status: 500 }, "We could not reach the server"],
    ["abort", "We could not reach the server"],
  ];
  for (const [answer, text] of cases) {
    state.answers["POST /signup"] = answer;
    await press(page, "Create account");
    await expect(alert(page)).toContainText(text);
    await expect(alert(page)).toBeFocused();
    await expect(field(page, "full_name")).toHaveValue("Ada Fixture");
  }
  state.answers["POST /signup"] = { status: 404 };
  await press(page, "Create account");
  await expect(page.getByRole("heading", { name: "We could not find that page" })).toBeVisible();
});

test("check your email is the same page for any address, and resend can be paused", async ({ page }) => {
  const { state } = await stubTrial(page);
  const shown: string[] = [];
  for (const email of ["new@example.test", "existing@example.test"]) {
    await page.goto("/sign-up");
    await fillSignUp(page, email);
    await press(page, "Create account");
    await expect(h1(page, "Check Your Email")).toBeFocused();
    shown.push((await page.locator("main").innerHTML()).replaceAll(email, "ADDRESS"));
  }
  expect(shown[0]).toBe(shown[1]);
  state.answers["POST /signup/resend"] = { status: 429, headers: { "Retry-After": "52" } };
  await press(page, "Resend link");
  await expect(alert(page)).toContainText("Resend paused");
  await expect(alert(page)).toContainText("in 52 seconds. Links already sent still work");
  await expect(page.getByRole("button", { name: "Resend link" })).toBeDisabled();
  await press(page, "Use a different email");
  await expect(field(page, "full_name")).toHaveValue("Ada Fixture");
  await expect(field(page, "company")).toHaveValue("Fixture Capital");
  await expect(field(page, "email")).toHaveValue("");
  await page.reload();
  await expect(h1(page, "Create Your Account")).toBeVisible();
  await expect(field(page, "full_name")).toHaveValue("");
});

test("the emailed link: every answer, the token out of the address, the password empty", async ({ page }) => {
  const { state } = await stubTrial(page);
  await openVerify(page);
  await press(page, "Confirm email");
  await expect(alert(page)).toContainText("Use at least 15 characters.");
  await expect(alert(page)).toContainText("Agree to continue.");
  const back: [Answer, string][] = [
    [{ status: 422, body: { errors: [{ field: "password", message: "This password is too common or has appeared in a breach. Choose another." }] } }, "too common"],
    [{ status: 429, headers: { "Retry-After": "120" } }, "Try again in 2 minutes."],
  ];
  for (const [answer, text] of back) {
    state.answers["POST /signup/verify"] = answer;
    await fillVerify(page);
    await press(page, "Confirm email");
    await expect(alert(page)).toContainText(text);
    await expect(field(page, "password")).toHaveValue("");
    await expect(field(page, "accept_terms")).toBeChecked();
  }
  for (const answer of [{ status: 503 }, "abort"] as Answer[]) {
    state.answers["POST /signup/verify"] = answer;
    await fillVerify(page);
    await press(page, "Confirm email");
    await expect(h1(page, "Email Not Confirmed Yet")).toBeFocused();
    await press(page, "Try again");
    await expect(field(page, "password")).toHaveValue("");
  }
  state.answers["POST /signup/verify"] = { status: 400 };
  await fillVerify(page);
  await press(page, "Confirm email");
  await expect(h1(page, "This Link No Longer Works")).toBeFocused();
  await expect(page.getByText("wait 15 minutes and open the link in your email again")).toBeVisible();
  await expect(page).toHaveURL(/\/verify$/);
  expect(await page.evaluate(() => JSON.stringify(history.state) + JSON.stringify(localStorage) + JSON.stringify(sessionStorage) + document.documentElement.innerHTML)).not.toContain(TOKEN);
  await page.reload();
  await expect(h1(page, "This Link No Longer Works")).toBeVisible();
});

test("someone signed in: the link waits for a sign out, the other pages leave", async ({ page }) => {
  const { sent } = await stubTrial(page, { access: "verified" });
  await page.goto("/sign-up");
  await expect(h1(page, "Home")).toBeVisible();
  await page.goto(`/verify?token=${TOKEN}`);
  await expect(h1(page, "You are signed in")).toBeVisible();
  await press(page, "Sign out and continue");
  await expect(h1(page, "Finish Setting Up")).toBeFocused();
  await fillVerify(page);
  await press(page, "Confirm email");
  await expect(h1(page, "Email Confirmed")).toBeVisible();
  expect(sent.find((s) => s.key === "POST /signup/verify")!.body).toMatchObject({ token: TOKEN });
});

test("company step: every answer", async ({ page }) => {
  const { state } = await stubTrial(page, { answers: { "GET /signup/google": LIMIT } });
  await page.goto("/sign-up/company");
  await expect(alert(page)).toContainText("Too many tries with Google");
  await expect(alert(page)).toContainText("Try again in 15 minutes.");
  await expect(alert(page)).not.toContainText("work email");
  delete state.answers["GET /signup/google"];
  await press(page, "Try again");
  await expect(field(page, "company")).toBeVisible();
  await expect(h1(page, "Name Your Company")).toBeFocused(); // the button it was on has gone
  await press(page, "Start 30-day trial");
  await expect(alert(page)).toContainText("Fix 2 things to continue");
  await field(page, "company").fill("Fixture Capital");
  await field(page, "accept_terms").check();
  const stay: [Answer, string][] = [
    [{ status: 422, body: { errors: [{ field: "company", message: "Enter your company name." }] } }, "Enter your company name."],
    [{ status: 429, headers: { "Retry-After": "900" } }, "Too many sign-up attempts"],
    [{ status: 500 }, "We could not reach the server"],
  ];
  for (const [answer, text] of stay) {
    state.answers["POST /signup/google"] = answer;
    await press(page, "Start 30-day trial");
    await expect(alert(page)).toContainText(text);
    await expect(field(page, "company")).toHaveValue("Fixture Capital");
  }
  const leave: [Answer, RegExp, string][] = [
    [{ status: 404 }, /\/sign-up$/, EXPIRED],
    [{ status: 409, body: { checks: { problem: "account_exists" } } }, /\/sign-in$/, "This email already has an account"],
    [{ status: 409, body: { checks: { problem: "trial_already_used" } } }, /\/sign-in$/, "You have already had a trial"],
    [{ status: 409, body: { checks: { problem: "sign_in_again" } } }, /\/sign-in$/, "Your trial is ready"],
  ];
  for (const [answer, url, title] of leave) {
    state.answers["POST /signup/google"] = answer;
    await page.goto("/sign-up/company");
    await field(page, "company").fill("Fixture Capital");
    await field(page, "accept_terms").check();
    await press(page, "Start 30-day trial");
    await expect(alert(page)).toContainText(title);
    await expect(page).toHaveURL(url);
  }
  state.answers["GET /signup/google"] = { status: 404 };
  await page.goto("/sign-up/company");
  await expect(h1(page, "Create Your Account")).toBeVisible();
});

test("switched off: no page, link or button", async ({ page }) => {
  await stubTrial(page, { config: { enabled: false, trial: null }, google: { enabled: false } });
  for (const url of ["/sign-up", "/sign-up/verify", "/sign-up/company", `/verify?token=${TOKEN}`]) {
    await page.goto(url);
    await expect(h1(page, "We could not find that page")).toBeVisible();
  }
  await page.goto("/sign-in");
  await expect(h1(page, "Sign In")).toBeVisible();
  await page.waitForLoadState("networkidle");
  await expect(page.getByRole("link", { name: "Create an account" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: GOOGLE_BUTTON })).toHaveCount(0);
});

test("switched off while the form is open: the page that replaces it takes the focus", async ({ page }) => {
  await stubTrial(page, { answers: { "POST /signup": { status: 404 } } });
  await page.goto("/sign-up");
  await fillSignUp(page);
  await press(page, "Create account");
  await expect(h1(page, "We could not find that page")).toBeFocused();
});

test("no trial: the plain form, and no company step", async ({ page }) => {
  await stubTrial(page, { config: { enabled: true, trial: null } });
  await page.goto("/sign-up");
  await expect(page.getByText("Start with your work email. We verify it next.")).toBeVisible();
  await page.waitForLoadState("networkidle");
  await expect(page.getByRole("button", { name: GOOGLE_BUTTON })).toHaveCount(0);
  await expect(page.getByText("read-only for another 30")).toHaveCount(0);
  await page.goto("/sign-up/company");
  await expect(page.getByRole("heading", { name: "We could not find that page" })).toBeVisible();
  await page.goto("/sign-in");
  await expect(page.getByRole("link", { name: "Create an account" })).toBeVisible();
  await expect(page.getByRole("button", { name: GOOGLE_BUTTON })).toBeVisible();
});

test("an unreadable switch offers a retry", async ({ page }) => {
  const { state } = await stubTrial(page, { answers: { "GET /signup/config": { status: 500 } } });
  await page.goto("/sign-up");
  await expect(alert(page)).toContainText("We could not reach the server");
  delete state.answers["GET /signup/config"];
  await press(page, "Try again");
  await expect(h1(page, "Create Your Account")).toBeVisible();
});

async function fits(page: Page) {
  for (const theme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
    await page.waitForFunction(() => !document.getAnimations().some((a) => a.playState === "running" && a.effect?.getTiming().iterations !== Infinity));
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  }
  for (const width of [768, 1024, 1440, 375]) {
    await page.setViewportSize({ width, height: 900 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  }
  const small = await page.locator("main :is(button, input:not([type=checkbox]), a.auth-footer-link, label.auth-check)").evaluateAll((nodes) =>
    nodes.filter((n) => n.getClientRects().length && n.getBoundingClientRect().height < 43.9).map((n) => n.outerHTML.slice(0, 80)));
  expect(small).toEqual([]);
}

test("axe in both themes, no sideways scroll and 44px targets on every new screen", async ({ page }) => {
  test.slow(); // eighteen axe runs
  const { state } = await stubTrial(page);
  await page.goto("/sign-up");
  await expect(page.getByRole("button", { name: GOOGLE_BUTTON })).toBeVisible();
  await press(page, "Create account");
  await fits(page);
  await fillSignUp(page);
  await press(page, "Create account");
  await expect(h1(page, "Check Your Email")).toBeVisible();
  await fits(page);
  await page.goto("/sign-up/company");
  await press(page, "Start 30-day trial");
  await fits(page);
  await openVerify(page);
  await press(page, "Confirm email");
  await fits(page);
  await fillVerify(page);
  await press(page, "Confirm email");
  await expect(h1(page, "Email Confirmed")).toBeVisible();
  await fits(page);
  await page.goto("/verify");
  await fits(page);
  state.access = "verified";
  await page.goto("/verify");
  await expect(h1(page, "You are signed in")).toBeVisible();
  await fits(page);
  state.access = "signin";
  await page.goto("/sign-in?google=failed");
  await expect(page.getByRole("button", { name: GOOGLE_BUTTON })).toBeVisible();
  await fits(page);
});

test("keyboard only, from sign up to a confirmed email", async ({ page }) => {
  await stubTrial(page);
  await page.goto("/sign-up");
  await keyboardFocus(page, page.getByRole("button", { name: GOOGLE_BUTTON }));
  await keyboardFocus(page, field(page, "full_name"));
  await page.keyboard.type("Ada Fixture");
  await page.keyboard.press("Tab");
  await page.keyboard.type("Fixture Capital");
  await page.keyboard.press("Tab");
  await page.keyboard.type("ada@example.test");
  await page.keyboard.press("Enter");
  await expect(h1(page, "Check Your Email")).toBeFocused();
  await keyboardFocus(page, page.getByRole("button", { name: "Resend link" }));
  await openVerify(page);
  await keyboardFocus(page, field(page, "password"));
  await page.keyboard.type(PASSWORD);
  await keyboardFocus(page, field(page, "accept_terms"));
  await page.keyboard.press("Space");
  await keyboardFocus(page, page.getByRole("button", { name: "Confirm email" }));
  await page.keyboard.press("Enter");
  await expect(h1(page, "Email Confirmed")).toBeFocused();
});

// ---- inside the app ------------------------------------------------------------------------------

const NOW = new Date("2026-12-06T12:00:00Z");
/** Auckland is already on the 7th at this instant, so a browser-zone count would be a day out. */
const endsIn = (days: number) => new Date(Date.parse("2026-12-06T12:00:00Z") + days * 86_400_000).toISOString();
const trial = (days: number, over: Record<string, unknown> = {}) => ({
  ends_at: endsIn(days), ended: false, delete_not_before: endsIn(days + 90), limits: { users: 3, projects: 10, storage_bytes: TRIAL.storage_bytes, monthly_emails: 100 }, ...over,
});
const organization = (over: Record<string, unknown> = {}) => ({ id: "o", demo: false, disabled_features: [], administrator: true, access_ended: false, suspended: null, trial: trial(20), ...over });
const strip = (page: Page) => page.getByRole("region", { name: "Organization status" });
async function preferences(page: Page, over: Record<string, unknown>) {
  await page.clock.setFixedTime(NOW);
  await stubPreferences(page, { me: { organization: organization(over), locale: "de-DE", time_zone: "Pacific/Auckland" } });
  await page.goto("/settings/preferences");
  await expect(page.getByRole("heading", { name: "Display" })).toBeVisible();
}

for (const administrator of [true, false]) {
  const role = administrator ? "administrator" : "member";
  const ending = administrator ? "To continue, contact XLR8 FLO support." : "Ask your organization administrator about continuing.";
  test(`strip, ${role}: none at 15 days, info to 4, warning from 3`, async ({ page }) => {
    await preferences(page, { administrator, trial: trial(15) });
    await expect(strip(page)).toHaveCount(0);
    for (const [days, title, tone] of [[14, "Your Trial Ends in 14 Days", "is-info"], [4, "Your Trial Ends in 4 Days", "is-info"], [3, "Your Trial Ends in 3 Days", "is-warning"], [1, "Your Trial Ends in 1 Day", "is-warning"], [0, "Your Trial Ends Today", "is-warning"], [-1, "Your Trial Ends Today", "is-warning"]] as const) {
      await preferences(page, { administrator, trial: trial(days) });
      await expect(strip(page).locator("strong")).toHaveText(title);
      await expect(strip(page).locator(".tenant-row")).toHaveClass(new RegExp(tone));
      await expect(strip(page)).toContainText(ending);
      expect(await strip(page).evaluate((n) => n.querySelector("a,button,input,[tabindex]") !== null)).toBe(false);
    }
  });
  test(`strip, ${role}: ended replaces the suspended row, with a locale date`, async ({ page }) => {
    await preferences(page, { administrator, trial: trial(-2, { ended: true }), suspended: { read_only_until: endsIn(28) } });
    await expect(strip(page).locator("strong")).toHaveText("Trial Ended");
    await expect(strip(page)).toContainText(`${administrator ? "View and export" : "view and export"} it until 04.01.2027`);
  });
}

test("an operator suspension of a trial shows the ordinary notice", async ({ page }) => {
  await preferences(page, { suspended: { read_only_until: endsIn(28) }, trial: trial(2) });
  await expect(strip(page).locator("strong")).toHaveText("Organization Suspended");
});

test("an ended trial uses its own words on a create route, and after the grace period", async ({ page }) => {
  await preferences(page, { trial: trial(-2, { ended: true }), suspended: { read_only_until: endsIn(28) } });
  await page.goto("/requisitions/new");
  await expect(page.getByText("Your trial has ended and your organization is read-only.")).toBeVisible();
  await page.route("**/api/v1/auth/me", (r) => r.fulfill({ contentType: "application/json", body: JSON.stringify({ organization: organization({ access_ended: true, trial: trial(-40, { ended: true }) }) }) }));
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Access Ended" })).toBeVisible();
  await expect(page.getByText("Its data is not deleted before")).toContainText("2027");
});

test("an ended trial uses its own words in the approval panel", async ({ page }) => {
  await stubApprovals(page);
  await page.route("**/api/v1/auth/me", (r) => r.fulfill({ contentType: "application/json", body: JSON.stringify({ organization: organization({ trial: trial(-2, { ended: true }), suspended: { read_only_until: endsIn(28) } }) }) }));
  await page.goto("/approvals?tab=pending");
  await expect(strip(page)).toBeVisible();
  await page.locator("tbody button").first().click();
  await expect(page.getByRole("dialog")).toContainText("no decision or comment can be recorded while the trial has ended.");
});

test("Your Trial comes first, and says what is included but not what is used", async ({ page }) => {
  await preferences(page, { trial: trial(10) });
  const card = page.getByRole("region", { name: "Your Trial" });
  await expect(page.locator(".preferences > section").first()).toHaveAttribute("id", "trial");
  await expect(card).toContainText("(in 10 days)");
  await expect(card).toContainText("3 users, 10 projects, 100 MB of files and 100 emails a month");
  await expect(card).not.toContainText(/used/i);
});

type Lists = { projects: number; vendors: number; workflows: number; fail?: string };
async function home(page: Page, over: Record<string, unknown>, lists: Lists) {
  await stubPreferences(page, { me: { organization: organization(over) } });
  const answer = (name: string, rows: unknown[]) => page.route(new RegExp(`/api/v1/${name}(\\?.*)?$`), (r) =>
    lists.fail === name ? r.fulfill({ status: 500, contentType: "application/json", body: "{}" }) : r.fulfill({ contentType: "application/json", body: JSON.stringify({ rows, next_cursor: null, total: rows.length }) }));
  await answer("projects", Array(lists.projects).fill({}));
  await answer("vendors", Array(lists.vendors).fill({}));
  await answer("workflows", [{ published_version: null }, ...Array(lists.workflows).fill({ published_version: 1 })]);
  await page.goto("/");
  await expect(h1(page, "Home")).toBeVisible();
  await page.waitForLoadState("networkidle");
}
const card = (page: Page) => page.getByRole("region", { name: "Getting Started" });

test("first run: none done, one done, all done, and a list that fails", async ({ page }) => {
  await home(page, {}, { projects: 0, vendors: 0, workflows: 0 });
  await expect(card(page)).toContainText("0 of 3 done");
  await expect(card(page).getByRole("button")).toHaveCount(3);
  await home(page, {}, { projects: 1, vendors: 0, workflows: 0 });
  await expect(card(page)).toContainText("1 of 3 done");
  await expect(card(page).getByRole("button")).toHaveCount(2);
  await home(page, {}, { projects: 1, vendors: 1, workflows: 1 });
  await expect(page.getByText("Setup is complete: you have a project, a vendor and an approval workflow.")).toBeVisible();
  await expect(card(page)).toHaveCount(0);
  await home(page, {}, { projects: 1, vendors: 1, workflows: 1, fail: "vendors" });
  await expect(card(page)).toContainText("2 of 3 done");
  await expect(card(page).getByRole("button", { name: "Add Vendor" })).toBeVisible();
});

for (const [name, over] of [["a member", { administrator: false }], ["an ended trial", { trial: trial(-1, { ended: true }) }], ["another plan", { trial: null }], ["a suspended organization", { suspended: { read_only_until: "2099-01-01T00:00:00Z" } }]] as const) {
  test(`first run is absent for ${name}`, async ({ page }) => {
    await home(page, over, { projects: 0, vendors: 0, workflows: 0 });
    await expect(card(page)).toHaveCount(0);
    await expect(page.getByText("Setup is complete")).toHaveCount(0);
  });
}

type Google = { enabled?: boolean; connected?: boolean; has_password?: boolean };
async function methods(page: Page, google: Google, url = "/settings/preferences") {
  const state = { google: { enabled: true, connected: true, has_password: true, ...google }, start: null as Answer | null, disconnect: null as Answer | null, reread: null as Answer | null };
  const sent: string[] = [];
  await stubPreferences(page, { me: { organization: organization({ trial: null }) } });
  const respond = (answer: Answer, r: import("@playwright/test").Route) => answer === "abort" ? r.abort() : r.fulfill({ status: answer.status, headers: { "Content-Type": "application/json", ...answer.headers }, body: answer.status === 204 ? undefined : JSON.stringify(answer.body ?? {}) });
  await page.route("**/api/v1/auth/csrf", (r) => r.fulfill({ status: 204, headers: { "Set-Cookie": "flo_csrf=test-csrf; Path=/; SameSite=Lax" } }));
  await page.route("**/api/v1/auth/google", (r) => respond((sent.length > 0 && state.reread) || { status: 200, body: state.google }, r));
  await page.route("**/api/v1/auth/google/start", (r) => respond(state.start ?? { status: 500 }, r));
  await page.route("**/api/v1/auth/google/disconnect", (r) => {
    sent.push("disconnect");
    if (!state.disconnect) state.google.connected = false;
    return respond(state.disconnect ?? { status: 204 }, r);
  });
  await page.goto(url);
  return { state, sent };
}
const signIn = (page: Page) => page.getByRole("region", { name: "Sign-In Methods" });

test("disconnect is offered with a password, asked, and said", async ({ page }) => {
  const { sent } = await methods(page, {});
  await signIn(page).getByRole("button", { name: "Disconnect Google" }).click();
  await expect(page.getByRole("dialog").getByRole("button", { name: "Cancel" })).toBeFocused();
  await page.getByRole("dialog").getByRole("button", { name: "Disconnect Google" }).click();
  await expect(signIn(page).getByRole("status").first()).toHaveText("Google is disconnected.");
  await expect(page.getByRole("heading", { name: "Sign-In Methods" })).toBeFocused();
  await expect(signIn(page).getByRole("button", { name: "Connect Google" })).toBeVisible();
  expect(sent).toEqual(["disconnect"]);
});

test("disconnect is absent without a password, with the way out said", async ({ page }) => {
  await methods(page, { has_password: false });
  await expect(signIn(page)).toContainText("Not set");
  await expect(signIn(page)).toContainText('Google is your only way in. To add a password, sign out and choose "Forgot your password?"');
  await expect(signIn(page).getByRole("button", { name: "Disconnect Google" })).toHaveCount(0);
});

test("an old sign-in shows the sign-in-again notice; last method and switched off are read again", async ({ page }) => {
  const { state } = await methods(page, {});
  // The stub changes only once the card has read it, so what is clicked is what was offered.
  const disconnect = async (change: () => void) => {
    const button = signIn(page).getByRole("button", { name: "Disconnect Google" });
    await expect(button).toBeVisible();
    change();
    await button.click();
    await page.getByRole("dialog").getByRole("button", { name: "Disconnect Google" }).click();
  };
  await disconnect(() => { state.disconnect = { status: 409 }; state.google.has_password = false; });
  await expect(signIn(page)).toContainText("Google is your only way in.");
  state.google.has_password = true;
  await page.reload();
  await disconnect(() => { state.disconnect = { status: 404 }; state.google.enabled = false; });
  await expect(signIn(page).getByRole("status")).toHaveText("Google sign-in is off.");
  state.google.enabled = true;
  await page.reload();
  await disconnect(() => { state.disconnect = { status: 403, headers: { "WWW-Authenticate": "step-up" } }; });
  await expect(signIn(page).getByRole("alert")).toContainText("Sign in again to continue");
  await expect(signIn(page)).toContainText("If you use Google, open Your Preferences again after you sign in.");
});

test("disconnect: the card stays when it cannot be read again, and a limit says the wait", async ({ page }) => {
  const { state } = await methods(page, {});
  const disconnect = async (answer: Answer) => {
    await expect(signIn(page).getByRole("button", { name: "Disconnect Google" })).toBeVisible();
    state.disconnect = answer;
    await signIn(page).getByRole("button", { name: "Disconnect Google" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Disconnect Google" }).click();
  };
  // The card is read before the next answer is set, so only the read after a disconnect can fail.
  const reload = async () => {
    state.reread = null;
    await page.reload();
    await expect(signIn(page).getByRole("button", { name: "Disconnect Google" })).toBeVisible();
  };
  for (const status of [429, 401]) {
    await disconnect({ status, headers: { "Retry-After": "120" } });
    await expect(signIn(page).getByRole("alert")).toContainText("Too many tries with Google. Nothing was changed. Try again in 2 minutes.");
    await reload();
  }
  state.reread = { status: 503 };
  await disconnect({ status: 409 });
  await expect(signIn(page).getByRole("alert")).toContainText("Google was not disconnected. Nothing was changed. Try again.");
  await expect(page.getByRole("heading", { name: "Sign-In Methods" })).toBeFocused();
  await disconnect({ status: 204 });
  await expect(signIn(page).getByRole("status").first()).toHaveText("Google is disconnected.");
  await expect(page.getByRole("heading", { name: "Sign-In Methods" })).toBeFocused();
  await expect(signIn(page)).toContainText("Not connected");
  await expect(signIn(page).getByRole("alert")).toHaveCount(0);
  await reload();
  state.reread = { status: 503 };
  await disconnect({ status: 404 });
  await expect(signIn(page).getByRole("status")).toHaveText("Google sign-in is off.");
});

test("connect: a limit is not an ended session, a plain 401 is", async ({ page }) => {
  const { state } = await methods(page, { connected: false });
  state.start = { status: 401, headers: { "Retry-After": "900" } };
  await signIn(page).getByRole("button", { name: "Connect Google" }).click();
  await expect(signIn(page).getByRole("alert")).toContainText("Too many tries with Google. Nothing was changed. Try again in 15 minutes.");
  await expect(page).toHaveURL(/\/settings\/preferences$/);
  state.start = { status: 403, headers: { "WWW-Authenticate": "step-up" } };
  await signIn(page).getByRole("button", { name: "Connect Google" }).click();
  await expect(signIn(page).getByRole("alert")).toContainText("Sign in again to continue");
  await page.reload();
  state.start = { status: 404 };
  await signIn(page).getByRole("button", { name: "Connect Google" }).click();
  await expect(signIn(page).getByRole("status")).toHaveText("Google sign-in is off.");
  await page.reload();
  state.start = { status: 401 };
  await expect(signIn(page).getByRole("button", { name: "Connect Google" })).toBeVisible();
  // The session really is over: a probe that still answers would send the sign-in page straight back here.
  await page.route("**/api/v1/auth/sessions", (r) => r.fulfill({ status: 401, contentType: "application/json", body: "{}" }));
  await signIn(page).getByRole("button", { name: "Connect Google" }).click();
  await expect(page).toHaveURL(/\/sign-in\?ended=1/);
});

for (const [value, text] of [["connected", "Google is connected."], ["failed", "Google was not connected."]] as const) {
  test(`back from Google in Your Preferences: ${value}`, async ({ page }) => {
    await methods(page, {}, `/settings/preferences?google=${value}`);
    await expect(signIn(page).getByRole("status")).toContainText(text);
    await expect(page.getByRole("heading", { name: "Sign-In Methods" })).toBeFocused();
    await expect(page).toHaveURL(/\/settings\/preferences$/);
  });
}

test("the card is absent when Google sign-in is off", async ({ page }) => {
  await methods(page, { enabled: false });
  await expect(page.getByRole("heading", { name: "Display" })).toBeVisible();
  await page.waitForLoadState("networkidle");
  await expect(signIn(page)).toHaveCount(0);
});

test("trial screens inside the app: axe, width and targets", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 900 });
  await methods(page, {});
  await page.route("**/api/v1/auth/me", (r) => r.fulfill({ contentType: "application/json", body: JSON.stringify({ theme: "system", locale: null, time_zone: null, onboarding_tour: "dismissed", organization: organization({ trial: trial(2) }) }) }));
  await page.reload();
  await expect(strip(page)).toBeVisible();
  for (const theme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
    await page.waitForFunction(() => !document.getAnimations().some((a) => a.playState === "running" && a.effect?.getTiming().iterations !== Infinity));
    expect((await new AxeBuilder({ page }).exclude(".command-trigger").analyze()).violations).toEqual([]);
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  const height = async (name: string) => (await page.getByRole("button", { name }).boundingBox())!.height;
  expect(await height("Disconnect Google")).toBeGreaterThan(43.9);
});

test("first run at 375px: targets, no sideways scroll, axe", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 900 });
  await home(page, {}, { projects: 0, vendors: 0, workflows: 0 });
  for (const button of await card(page).getByRole("button").all()) expect((await button.boundingBox())!.height).toBeGreaterThan(43.9);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  for (const theme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
    await page.waitForFunction(() => !document.getAnimations().some((a) => a.playState === "running" && a.effect?.getTiming().iterations !== Infinity));
    expect((await new AxeBuilder({ page }).include(".first-run").analyze()).violations).toEqual([]);
  }
});

test("keyboard only: the company step, Getting Started and disconnect", async ({ page }) => {
  const { sent } = await stubTrial(page);
  await page.goto("/sign-up/company");
  await keyboardFocus(page, field(page, "company"));
  await page.keyboard.type("Fixture Capital");
  await keyboardFocus(page, field(page, "accept_terms"));
  await page.keyboard.press("Space");
  await keyboardFocus(page, page.getByRole("button", { name: "Start 30-day trial" }));
  await page.keyboard.press("Enter");
  await expect(h1(page, "Secure Your Account")).toBeVisible();
  expect(sent.map((s) => s.key)).toContain("POST /signup/google");

  await home(page, {}, { projects: 0, vendors: 0, workflows: 0 });
  await keyboardFocus(page, card(page).getByRole("button", { name: "Create Project" }));

  const { sent: disconnected } = await methods(page, {});
  await keyboardFocus(page, signIn(page).getByRole("button", { name: "Disconnect Google" }));
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog").getByRole("button", { name: "Cancel" })).toBeFocused();
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Sign-In Methods" })).toBeFocused();
  expect(disconnected).toEqual(["disconnect"]);
});

test("the sign-up pages have a heading while they load", async ({ page }) => {
  await stubTrial(page);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.route("**/api/v1/signup/config", () => undefined); // never answers
  for (const url of ["/sign-up", "/sign-up/company", `/verify?token=${TOKEN}`]) {
    await page.goto(url);
    await expect(h1(page, "Loading")).toBeVisible();
    await page.waitForFunction(() => document.getAnimations().length === 0);
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  }
});

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { CALLBACK, connection, preview, QUERY, refusal, stepUp, stubAssistants } from "./assistants-fixture";

const h1 = (page: Page, name: string) => expect(page.getByRole("heading", { level: 1, name })).toBeFocused();
const axe = async (page: Page) => {
  // The card fades in; contrast is measured once it has.
  await page.waitForFunction(() => !document.getAnimations().some(a => a.playState === "running" && a.effect?.getComputedTiming().iterations !== Infinity));
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
};
const noSideScroll = async (page: Page) => {
  for (const width of [375, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth), `${width}px`).toBeLessThanOrEqual(0);
  }
};

for (const theme of ["light", "dark"] as const) {
  test(`consent, card and admin page pass axe and fit every width in ${theme} theme`, async ({ page }) => {
    await page.addInitScript(value => localStorage.setItem("xlr8flo.theme", value), theme);
    await stubAssistants(page, { organizations: 2, request: { body: preview({ loopback: true, redirect_host: "localhost" }) } });
    await page.goto(`/connect-assistant${QUERY}`);
    await h1(page, "Connect Example Assistant?");
    await axe(page);
    await noSideScroll(page);
    await page.goto("/settings/preferences");
    await expect(page.getByRole("heading", { name: "Connected Assistants" })).toBeVisible();
    await axe(page);
    await noSideScroll(page);
    await page.goto("/settings/ai-assistants");
    await expect(page.getByRole("table")).toBeVisible();
    await axe(page);
    await noSideScroll(page);
  });
}

test("the consent screen shows both warnings; keyboard reaches Connect and returns to the assistant", async ({ page }) => {
  await stubAssistants(page, { organizations: 2, request: { body: preview({ loopback: true, redirect_host: "localhost" }) } });
  await page.goto(`/connect-assistant${QUERY}`);
  await h1(page, "Connect Example Assistant?");
  await expect(page.getByText("After you agree, you go to localhost.")).toBeVisible();
  await expect(page.getByText("This assistant runs on your computer")).toBeVisible();
  await expect(page.getByRole("link", { name: "Switch organization first." })).toHaveAttribute("href", /^\/sign-in\/organization\?return=%2Fconnect-assistant%3F/);
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: "Connect" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(`${CALLBACK}?code=one&state=xyz`);
});

test("an organization switched in another tab is shown before anything connects", async ({ page }) => {
  await stubAssistants(page, { organizations: 2 });
  let current = preview();
  const sent: unknown[] = [];
  await page.route("**/api/v1/oauth/request", route => route.fulfill({ json: current }));
  await page.route("**/api/v1/oauth/consent", route => {
    const expected = route.request().postDataJSON().expected_organization_id;
    sent.push(expected);
    return expected === current.organization_id
      ? route.fulfill({ json: { redirect_to: `${CALLBACK}?code=one&state=xyz` } })
      : route.fulfill({ status: 409, json: { status: 409, title: "Conflict", type: "about:blank", correlation_id: "fixture", checks: { problem: "organization_changed" } } });
  });
  await page.goto(`/connect-assistant${QUERY}`);
  await expect(page.getByText("Acme", { exact: true })).toBeVisible();
  const first = current.organization_id;
  current = preview({ organization_id: "00000000-0000-4000-8000-0000000000b2", organization_name: "Borealis" });
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByRole("alert")).toContainText("Nothing was connected. Your organization changed in another tab.");
  await expect(page.getByText("Borealis", { exact: true })).toBeVisible();
  await expect(page.getByText("Acme", { exact: true })).toHaveCount(0);
  await axe(page);
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page).toHaveURL(`${CALLBACK}?code=one&state=xyz`);
  expect(sent).toEqual([first, current.organization_id]);
});

test("the page has its own title while the session is still being checked", async ({ page }) => {
  await stubAssistants(page);
  let answer = () => {};
  const held = new Promise<void>(resolve => { answer = resolve; });
  await page.route("**/api/v1/auth/sessions", async route => { await held; await route.fallback(); });
  await page.goto(`/connect-assistant${QUERY}`);
  await expect(page.getByText("Checking your session")).toBeVisible();
  await expect(page).toHaveTitle(/^Connect an AI Assistant/);
  answer();
  await h1(page, "Connect Example Assistant?");
});

test("Cancel returns to the assistant with access_denied", async ({ page }) => {
  await stubAssistants(page);
  await page.goto(`/connect-assistant${QUERY}`);
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(page).toHaveURL(`${CALLBACK}?error=access_denied&state=xyz`);
});

test("a faulty request leaves for the assistant only when the person says so", async ({ page }) => {
  await stubAssistants(page, { request: refusal({ problem: "invalid_scope", redirect_to: `${CALLBACK}?error=invalid_scope&state=xyz` }, 400) });
  await page.goto(`/connect-assistant${QUERY}`);
  await h1(page, "We Could Not Check This Request");
  await expect(page).toHaveURL(url => url.pathname === "/connect-assistant");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: "Go back to assistant.example" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(`${CALLBACK}?error=invalid_scope&state=xyz`);
});

test("a name holding markup, 300 characters long, is shown as text and does not overflow", async ({ page }) => {
  const name = `<img src=x onerror=alert(1)>${"A".repeat(272)}`;
  await stubAssistants(page, { request: { body: preview({ client_name: name }) } });
  await page.goto(`/connect-assistant${QUERY}`);
  await h1(page, `Connect ${name}?`);
  await expect(page.locator("main img")).toHaveCount(0);
  await noSideScroll(page);
});

for (const [state, answer, heading] of [
  ["unverified", refusal({ problem: "client_not_verified" }), "We Could Not Verify This Assistant"],
  ["off", refusal({ problem: "assistants_off" }, 403), "AI Assistants Are Off"],
  ["failed", { status: 500 }, "We Could Not Check This Request"],
  ["faulty", refusal({ problem: "invalid_scope", redirect_to: `${CALLBACK}?error=invalid_scope&state=xyz` }, 400), "We Could Not Check This Request"],
] as const) {
  test(`the ${state} state has no Connect and passes axe`, async ({ page }) => {
    await stubAssistants(page, { request: answer });
    await page.goto(`/connect-assistant${QUERY}`);
    await h1(page, heading);
    await expect(page.getByRole("button", { name: "Connect" })).toHaveCount(0);
    await axe(page);
  });
}

for (const from of ["/connect-assistant" + QUERY, "/settings/ai-assistants"]) {
  test(`step-up from ${from.split("?")[0]} signs out and keeps the full address; a failed sign-out says so`, async ({ page }) => {
    let fail = true;
    await stubAssistants(page, { consent: stepUp, put: stepUp, organization: { body: { enabled: false, connections: [] } } });
    await page.route("**/api/v1/auth/logout", route => route.fulfill({ status: fail ? 500 : 200, contentType: "application/json", body: "{}" }));
    await page.goto(from);
    if (from.startsWith("/connect")) await page.getByRole("button", { name: "Connect" }).click();
    else await page.getByRole("checkbox", { name: "Let people connect AI assistants" }).click();
    const again = page.getByRole("button", { name: "Sign In Again" });
    await expect(again).toBeFocused();
    await axe(page);
    await again.click();
    await expect(page.getByText("We could not sign you out")).toBeVisible();
    fail = false;
    await again.click();
    await expect(page).toHaveURL(url => url.pathname === "/sign-in" && url.searchParams.get("return") === from);
  });
}

test("disconnect from preferences: safe button first, focus returns, then moves to the heading", async ({ page }) => {
  const calls = await stubAssistants(page);
  await page.goto("/settings/preferences");
  const opener = page.getByRole("button", { name: "Disconnect Example Assistant" });
  await opener.press("Enter");
  await expect(page.getByRole("dialog").getByRole("button", { name: "Cancel" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(opener).toBeFocused();
  await opener.press("Enter");
  await page.getByRole("dialog").getByRole("button", { name: "Disconnect" }).click();
  await expect(page.getByRole("heading", { name: "Connected Assistants" })).toBeFocused();
  await expect(page.getByText("Example Assistant disconnected.")).toBeVisible();
  await expect(page.getByText(/No assistants connected/)).toBeVisible();
  expect(calls).toEqual([`DELETE /api/v1/auth/assistants/${connection().id}`]);
});

test("an administrator disconnects a person's assistant and switches the feature off and on", async ({ page }) => {
  const calls = await stubAssistants(page);
  await page.goto("/settings/ai-assistants");
  const box = page.getByRole("checkbox", { name: "Let people connect AI assistants" });
  await page.getByRole("button", { name: "Disconnect Example Assistant for Ada" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Disconnect" }).click();
  await expect(page.getByRole("heading", { name: "Connections" })).toBeFocused();
  await box.click();
  await expect(page.getByRole("dialog")).toContainText("0 connections end now.");
  await page.getByRole("button", { name: "Switch Off" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("AI assistants are off.")).toBeVisible();
  await expect(box).toBeFocused();
  await expect(box).not.toBeChecked();
  await box.click();
  await expect(page.getByText("AI assistants are on.")).toBeVisible();
  expect(calls).toEqual([`DELETE /api/v1/organization/ai-assistants/${connection().id}`, 'PUT {"enabled":false}', 'PUT {"enabled":true}']);
});

test("somebody who is not an administrator sees why, and no switch", async ({ page }) => {
  await stubAssistants(page, { organization: { status: 403 }, own: { body: { enabled: false, can_manage: false, connections: [] } } });
  await page.goto("/settings/ai-assistants");
  await expect(page.getByText("You need the organization administrator role")).toBeVisible();
  await expect(page.getByRole("checkbox")).toHaveCount(0);
  await page.goto("/settings/preferences");
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Connected Assistants" })).toHaveCount(0);
});

test("while the product switch is off, an administrator is told so and not that a role is missing", async ({ page }) => {
  await stubAssistants(page, { organization: { status: 404 } });
  await page.goto("/administration");
  await page.getByRole("link", { name: "AI Assistants" }).click();
  await expect(page.getByText("AI assistants are not available yet.")).toBeVisible();
  await expect(page.getByText("organization administrator role")).toHaveCount(0);
  await expect(page.getByRole("checkbox")).toHaveCount(0);
  await axe(page);
});

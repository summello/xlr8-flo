import { expect, test, type Page } from "@playwright/test";

type Posted = { body: Record<string, unknown>; headers: Record<string, string> }[];

async function stub(page: Page, status = 201): Promise<Posted> {
  const posts: Posted = [];
  const json = (body: unknown, code = 200) => ({ status: code, contentType: "application/json", headers: { "x-correlation-id": "err-777" }, body: JSON.stringify(body) });
  await page.route("**/api/v1/auth/sessions", (r) => r.fulfill(json([])));
  await page.route("**/api/v1/auth/organizations", (r) => r.fulfill(json({ items: [], current_org_id: "x" })));
  await page.route("**/api/v1/feedback", (r) => {
    posts.push({ body: r.request().postDataJSON(), headers: r.request().headers() });
    return r.fulfill(status === 201 ? json({ id: "f1", created_at: "2026-12-10T00:00:00Z" }, 201) : json({ title: "Boom", detail: "Feedback could not be saved." }, status));
  });
  return posts;
}

const open = async (page: Page) => {
  await page.goto("/settings/preferences?q=secret#top");
  await page.locator(".app-shell").waitFor();
  await page.getByText("Account menu").click();
  await page.getByRole("button", { name: "Send Feedback" }).click();
  return page.getByRole("dialog", { name: "Send Feedback" });
};

test("send feedback: empty is refused, then sent with the pathname only", async ({ page }) => {
  const posts = await stub(page);
  const dialog = await open(page);
  await expect(dialog.getByText("Page: /settings/preferences")).toBeVisible();
  await dialog.getByRole("button", { name: "Send" }).click();
  await expect(dialog.getByRole("alert")).toContainText("Message: Enter a message.");
  await expect(dialog.getByLabel("Message")).toHaveAccessibleDescription("Enter a message.");
  expect(posts).toHaveLength(0);
  await dialog.getByLabel("Message").fill("The page is slow");
  await dialog.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("Thanks — your feedback was sent.")).toBeVisible();
  expect(posts[0]!.body).toMatchObject({ message: "The page is slow", route: "/settings/preferences" });
  expect(JSON.stringify(posts[0]!.body)).not.toContain("secret");
  expect(posts[0]!.headers["idempotency-key"]).toBeTruthy();
});

test("keyboard only: open, type, send; a failure keeps the message and shows its reference", async ({ page }) => {
  await stub(page, 500);
  await page.goto("/settings/preferences");
  await page.locator(".app-shell").waitFor();
  await page.getByText("Account menu").focus();
  await page.keyboard.press("Enter");
  await page.getByRole("button", { name: "Send Feedback" }).focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", { name: "Send Feedback" });
  await expect(dialog.getByLabel("Message")).toBeFocused();
  await page.keyboard.type("Kept text");
  await dialog.getByRole("button", { name: "Send" }).focus();
  await page.keyboard.press("Enter");
  await expect(dialog.getByRole("alert")).toContainText("Your message is kept.");
  await expect(dialog.getByRole("alert")).toContainText("err-777");
  await expect(dialog.getByLabel("Message")).toHaveValue("Kept text");
});

test("after in-app navigation the dialog carries the current page and last reference", async ({ page }) => {
  const posts = await stub(page);
  await page.route("**/api/v1/approvals/**", (r) => r.fulfill({ status: 500, contentType: "application/json", headers: { "x-correlation-id": "late-888" }, body: JSON.stringify({ title: "Boom" }) }));
  await page.goto("/settings/preferences");
  await page.locator(".app-shell").waitFor();
  await page.getByText("Account menu").click();
  await page.getByRole("link", { name: "Approval Availability" }).click();
  await expect(page).toHaveURL(/\/approvals\/availability$/);
  await expect(page.getByText("late-888").first()).toBeVisible();
  // The menu stays open after an in-app link; open it only if it closed.
  if (!(await page.locator("details.account-menu").evaluate((node) => (node as HTMLDetailsElement).open))) await page.getByText("Account menu").click();
  await page.getByRole("button", { name: "Send Feedback" }).click();
  const dialog = page.getByRole("dialog", { name: "Send Feedback" });
  await expect(dialog.getByText("Page: /approvals/availability")).toBeVisible();
  await expect(dialog.getByText("Reference: late-888")).toBeVisible();
  await dialog.getByRole("button", { name: "Send" }).click();
  await dialog.getByLabel("Message").fill("x");
  await dialog.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("Thanks — your feedback was sent.")).toBeVisible();
  expect(posts[0]!.body).toMatchObject({ route: "/approvals/availability", correlation_id: "late-888" });
});

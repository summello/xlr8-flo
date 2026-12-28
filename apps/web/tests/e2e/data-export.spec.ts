import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { failed, ready, stubDataExport } from "./data-export-fixture";

const open = async (page: Page) => {
  await page.goto("/settings/data-export");
  await page.getByRole("heading", { name: "Request an Export", level: 2 }).waitFor();
};

test("empty list, request, then the new export shows as queued; the request is idempotent and CSRF-protected", async ({ page }) => {
  const state = await stubDataExport(page);
  await open(page);
  await expect(page.getByText("No exports yet. Request one above.")).toBeVisible();
  await page.getByRole("button", { name: "Request Export" }).click();
  await expect(page.getByText("Export requested.")).toBeVisible();
  await expect(page.getByText("Queued")).toBeVisible();
  expect(state.writes[0]!.headers["idempotency-key"]).toBeTruthy();
  expect(state.writes[0]!.headers["x-csrf-token"]).toBeDefined();
  await expect(page.getByRole("button", { name: "Request Export" })).toBeDisabled();
});

test("ready and failed exports: parts download, the failure says what happened", async ({ page }) => {
  const state = await stubDataExport(page, { rows: [ready, failed] });
  await open(page);
  await expect(page.getByText("Ready", { exact: true })).toBeVisible();
  await expect(page.getByText("The file for attachment 7 is missing from storage.")).toBeVisible();
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: /^Download files-1\.zip, 50 MB/ }).click();
  expect((await download).suggestedFilename()).toBe("files-1.zip");
  expect(state.downloads).toEqual([`${ready.id}/2`]);
  await expect(page.getByText("Downloaded files-1.zip.")).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("a second request while one is open shows the conflict and keeps the page usable", async ({ page }) => {
  await stubDataExport(page, { conflict: true });
  await open(page);
  await page.getByRole("button", { name: "Request Export" }).click();
  await expect(page.getByRole("alert").getByText("An export is already running.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Request Export" })).toBeEnabled();
});

test("a person without the administrator role sees the reason, not the page", async ({ page }) => {
  await stubDataExport(page, { denied: true });
  await page.goto("/settings/data-export");
  await expect(page.getByText("You need the organization administrator role to see this page.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Request Export" })).toHaveCount(0);
});

for (const theme of ["light", "dark"] as const) {
  test(`without the vendor details permission, request and download say why and keep the list, by keyboard, in ${theme}`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme });
    const state = await stubDataExport(page, { rows: [ready], refuse: {} });
    await open(page);
    const why = page.getByRole("alert").getByText("You also need permission to view vendor bank and tax details. Contact Support to change your role.");
    for (const name of [/^Request Export$/, /^Download data-1\.zip/]) {
      await page.getByRole("button", { name }).focus();
      await page.keyboard.press("Enter");
      await expect(why).toBeVisible();
      await expect(page.getByRole("button", { name: /^Download data-1\.zip/ })).toBeVisible();
    }
    expect(state.downloads).toEqual([]);
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

test("a refusal with another cause keeps its own words", async ({ page }) => {
  await stubDataExport(page, { refuse: { problem: "organization_access_ended" } });
  await open(page);
  await page.getByRole("button", { name: "Request Export" }).click();
  await expect(page.getByRole("alert")).toContainText("You do not have permission.");
  await expect(page.getByRole("alert")).not.toContainText("vendor bank");
});

test("keyboard-only: request, then reach and activate a download", async ({ page }) => {
  const state = await stubDataExport(page, { rows: [ready] });
  await open(page);
  await page.getByRole("button", { name: "Request Export" }).focus();
  await expect(page.getByRole("button", { name: "Request Export" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Export requested.")).toBeVisible();
  const first = page.getByRole("button", { name: /^Download data-1\.zip/ });
  await first.focus();
  await expect(first).toBeFocused();
  const download = page.waitForEvent("download");
  await page.keyboard.press("Enter");
  expect((await download).suggestedFilename()).toBe("data-1.zip");
  expect(state.downloads).toEqual([`${ready.id}/1`]);
});

test("an administrator in the read-only grace period still sees the button and can request", async ({ page }) => {
  const state = await stubDataExport(page);
  // Registered after the fixture, so it wins: administrator, suspended, still inside grace.
  await page.route("**/api/v1/auth/me", (r) => r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ identity_id: "33333333-3333-4333-8333-333333333333", organization: { id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", demo: false, administrator: true, access_ended: false, suspended: { read_only_until: "2099-12-31T00:00:00Z" } } }) }));
  await open(page);
  await page.getByRole("button", { name: "Request Export" }).click();
  await expect(page.getByText("Export requested.")).toBeVisible();
  expect(state.writes).toHaveLength(1);
});

test("polling continues after one failed refresh and shows the finished export", async ({ page }) => {
  await page.clock.install();
  const queued = { ...ready, id: "00000000-0000-4000-8000-000000000009", status: "queued", parts: [], finished_at: null, expires_at: null };
  const state = await stubDataExport(page, { rows: [queued] });
  let gets = 0;
  await page.route("**/api/v1/organization/export", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    gets += 1;
    if (gets === 2) return route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ detail: "Try again." }) });
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(gets > 2 ? [ready] : state.rows) });
  });
  await open(page);
  await expect(page.getByText("Queued")).toBeVisible();
  await page.clock.runFor(61_000); // the refresh that fails
  await page.clock.runFor(61_000); // polling must still be alive
  await expect(page.getByText("Ready", { exact: true })).toBeVisible();
});

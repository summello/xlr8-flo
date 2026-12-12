import { expect, test } from "@playwright/test";
import { projectId, stubProjects } from "../../e2e/projects-fixture";
import { activate, announce, axe, reducedMotionSame, reflow, tabTo, THEMES, typeInto, useTheme } from "./helpers";

// Many keyboard steps, each with an axe pass in a theme: well past the 30 s CI default.
test.setTimeout(180_000);

// Path 2: create a project and submit it (draft -> approval pending). Keyboard only; the API is mocked.
for (const theme of THEMES) {
  test(`path 2 create a project and submit it by keyboard only (${theme})`, async ({ page }) => {
    await useTheme(page, theme);
    await stubProjects(page);
    await page.goto("/projects/new");
    await page.locator(".project-form").waitFor();
    await expect(page.locator("#project-bu_id option")).toHaveCount(2);
    await axe(page, "new project form");
    await reflow(page);
    await reducedMotionSame(page, page.getByRole("button", { name: "Create project", exact: true }));
    await expect(page.locator("#project-bu_id option")).toHaveCount(2);

    // Required-field failure first: the summary takes focus (A11Y-006).
    await announce(page, () => activate(page, page.getByRole("button", { name: "Create project", exact: true })), /Review the fields below/);
    await expect(page.locator(".error-summary")).toBeFocused();
    await axe(page, "new project error summary");

    await tabTo(page, page.getByLabel(/^Business unit\s*\*?$/));
    await page.keyboard.type("INFRA");
    for (const [label, value] of [["Project name", "Plant renewal"], ["Department", "D"], ["Ledger account", "L"]]) {
      await typeInto(page, page.getByLabel(new RegExp(`^${label}\\s*\\*?$`)), value!);
    }
    await announce(page, () => activate(page, page.getByRole("button", { name: "Create project", exact: true })), /Plant renewal/);
    await expect(page).toHaveURL(new RegExp(projectId));
    await expect(page.locator(".project-record-heading")).toBeVisible();
    await axe(page, "project record (draft)");

    await announce(page, () => activate(page, page.getByRole("button", { name: "Approval pending", exact: true })), "Project status changed to Approval pending");
    await expect(page.locator('.project-record-heading [data-status="approval_pending"]')).toBeVisible();
    // A11Y-007: the new status is announced, or focus returns to a named control.
    await axe(page, "project record (approval pending)");
  });
}

import { expect, test, type Page } from "@playwright/test";
import { buId, dimensions, grantId, stubReporting } from "../../e2e/reporting-fixture";
import { activate, announce, axe, press, reducedMotionSame, reflow, tabTo, THEMES, useTheme } from "./helpers";

test.setTimeout(180_000); // Many keyboard steps, each with an axe pass in a theme: well past the 30 s CI default.

// Path 7: reporting. Filter, breakdown, export. Keyboard only; the API is mocked.
const facet = (page: Page) => page.locator(".reporting-filters");
const exportGroup = (page: Page) => page.getByRole("group", { name: "Export" });

for (const theme of THEMES) {
  test(`path 7 reporting filter, breakdown and export by keyboard only (${theme})`, async ({ page }) => {
    await useTheme(page, theme);
    await stubReporting(page, { dimensions, exportDelayMs: 200 });
    await page.goto("/reporting");
    await expect(page.getByRole("table", { name: "Business Units" })).toBeVisible();
    await axe(page, "reporting");
    await reflow(page);
    await reducedMotionSame(page, facet(page).locator("summary"));

    // Filter: open the facet, tick a tag, apply.
    await activate(page, facet(page).locator("summary"));
    await tabTo(page, facet(page).getByRole("group", { name: "Funding Source" }).getByLabel("Grant", { exact: true }));
    await press(page, "Space");
    await axe(page, "filter facet open");
    await announce(page, () => activate(page, page.getByRole("button", { name: "Apply filters" })), /Filters applied: 1\./);
    await expect(page).toHaveURL(new RegExp(`tag=${grantId}`));
    await axe(page, "filter applied");

    // Breakdown: type-ahead on the select, as macOS opens a popup on arrows.
    await tabTo(page, page.getByRole("combobox", { name: "Break down by" }));
    await announce(page, () => page.keyboard.press("f"), /Breakdown by Funding Source shown/);
    await expect(page.getByRole("table", { name: "By Funding Source" })).toBeVisible();
    await axe(page, "breakdown");

    // Export: the result is told in a live region (A11Y-007) and focus stays on the button.
    const pdf = exportGroup(page).getByRole("button", { name: "PDF" });
    await tabTo(page, pdf, "Shift+Tab"); // the export bar sits above the breakdown select; Tab onward would leave the page
    const download = page.waitForEvent("download");
    await announce(page, () => press(page, "Enter"), "Downloaded");
    await download;
    await expect(exportGroup(page).getByRole("status")).toContainText("Downloaded");
    await expect(pdf).toBeFocused();
    await axe(page, "export done");

    // A unit page, reached by its link.
    await page.goto("/reporting");
    await activate(page, page.getByRole("table", { name: "Business Units" }).getByRole("link").first());
    await expect(page).toHaveURL(new RegExp(`/reporting/units/${buId}$`));
    await axe(page, "reporting unit");
  });
}

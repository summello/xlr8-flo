import { expect, test } from "@playwright/test";
import { notification, stubNotifications } from "../../e2e/notifications-fixture";
import { stubPreferences } from "../../e2e/preferences-fixture";
import { activate, announce, axe, press, reducedMotionSame, reflow, tabTo, THEMES, useTheme } from "./helpers";

test.setTimeout(180_000); // Many keyboard steps, each with an axe pass in a theme: well past the 30 s CI default.

// Path 9: notifications and preferences. Keyboard only; the API is mocked.
const items = [notification(1, false), notification(2, false), notification(3, true)];

for (const theme of THEMES) {
  test(`path 9 notifications and preferences by keyboard only (${theme})`, async ({ page }) => {
    await useTheme(page, theme);
    await stubNotifications(page, items);
    await page.goto("/organization");
    await page.locator(".app-shell").waitFor();

    const bell = page.getByRole("button", { name: /^Notifications/ });
    await tabTo(page, bell);
    await press(page, "Enter");
    const panel = page.getByRole("region", { name: "Notifications" });
    await expect(panel).toBeVisible();
    await axe(page, "notification panel");
    await announce(page, () => activate(page, panel.getByRole("button", { name: "Mark All as Read" })), "All notifications marked as read.");
    await expect(panel.getByRole("button", { name: "Mark All as Read" })).toBeDisabled();
    await press(page, "Escape");
    await expect(bell).toBeFocused();

    await page.goto("/notifications");
    await expect(page.getByRole("heading", { level: 1, name: "Notifications" })).toBeVisible();
    await axe(page, "notifications page");
    await reflow(page);
    await reducedMotionSame(page, page.getByRole("tab", { selected: true }));
    await tabTo(page, page.getByRole("tab", { selected: true })); // roving tabindex: arrows move between tabs
    await press(page, "ArrowRight"); // moving focus to a selected tab is announced by the tab role itself, not a status message
    await expect(page.getByRole("tab", { name: "Unread" })).toHaveAttribute("aria-selected", "true");

    // Preferences.
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await stubPreferences(page);
    await page.goto("/settings/preferences");
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await axe(page, "preferences");
    await reflow(page);
    await reducedMotionSame(page, page.getByRole("radio", { checked: true }).first());
    await tabTo(page, page.getByRole("radio", { checked: true }).first()); // a radio group is one tab stop: the checked one
    await press(page, "ArrowRight");
    await announce(page, () => activate(page, page.getByRole("button", { name: "Save Display" })), "Saved.");
    await expect(page.getByText("Saved.")).toBeVisible();
    await tabTo(page, page.getByRole("checkbox", { name: "Approval requested: In the App" }));
    await press(page, "Space");
    await announce(page, () => activate(page, page.getByRole("button", { name: "Save Notifications" })), /Saved\./);
    await expect(page.getByText("Saved.")).toHaveCount(2);
    await axe(page, "preferences saved");
  });
}

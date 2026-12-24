import type { Route } from "@playwright/test";

// E18-S04 (TEN-004): the server's 409 body; each screen must show its `detail`.
export const planLimit = (limit: "users" | "projects" | "storage") => ({
  users: "Your plan allows 25 users and all are in use. Withdraw an invitation, deactivate a user, or contact XLR8 FLO support to upgrade your plan.",
  projects: "Your plan allows 500 projects and all are in use. Contact XLR8 FLO support to upgrade your plan.",
  storage: "This file would take your organization over its 1 GB storage limit. Contact XLR8 FLO support to upgrade your plan.",
})[limit];

export const refuse = (route: Route, limit: "users" | "projects" | "storage") => route.fulfill({
  status: 409,
  contentType: "application/json",
  body: JSON.stringify({ type: "about:blank", title: "Conflict", status: 409, detail: planLimit(limit), checks: { problem: "plan_limit_reached", limit, used: "1", max: "1" } }),
});

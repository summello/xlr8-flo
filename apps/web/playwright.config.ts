import { createHash } from "node:crypto";

import { defineConfig } from "@playwright/test";

// One port per checkout. Story worktrees run their suites concurrently, and a fixed
// port made `reuseExistingServer` hand a run the *other* worktree's dev server —
// which serves different code and fails tests that have nothing wrong with them.
// E2E_PORT overrides it when something else already holds the hashed port.
const port =
  Number(process.env.E2E_PORT) ||
  4173 + (createHash("sha256").update(import.meta.dirname).digest()[0]! % 200);
const url = `http://127.0.0.1:${port}`;

export default defineConfig({
  testDir: ".",
  testMatch: ["e2e/**/*.e2e.ts", "tests/{a11y,e2e}/**/*.spec.ts"],
  fullyParallel: true,
  // ponytail: cap browser contention at two workers; use --workers on an idle host.
  workers: 2,
  // A pass on retry is reported as flaky, not hidden.
  // ponytail: drop the CI retry after three consecutive green milestone runs with zero flakes.
  retries: 1, // local too (4 Dec 2026): the loaded host flaked invitation/organizations specs on every E17-S07 submit
  // Locally the dev server transforms modules on demand: a full page load took ~10 s at load ~8,
  // so a spec with three navigations overran 30 s. CI serves the built bundle and keeps 30 s.
  timeout: process.env.CI ? 30_000 : 90_000,
  use: {
    baseURL: url,
  },
  // Frame time is wall-clock, so the budget test runs alone after everything else: beside
  // parallel workers it measured 27 ms against a 20 ms budget on a healthy machine.
  projects: [
    { name: "main", grepInvert: /frame budget/ },
    { name: "perf", grep: /frame budget/, dependencies: ["main"] },
  ],
  // Local runs serve the built bundle too (6 Dec 2026): six dark-theme axe specs failed only on the
  // Vite dev server, on a clean milestone tip, and passed on build + preview and in CI. The gate
  // tests what ships. Never reuse a server: a leftover preview serves a stale build.
  webServer: {
    command: `npm run build && npm run preview -- --host 127.0.0.1 --port ${port} --strictPort`,
    timeout: 300_000,
    reuseExistingServer: false,
    url,
  },
});

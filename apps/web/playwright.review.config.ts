import base from "./playwright.config";

// The UI review's capture (docs/design/ui-review-m7.md): the same suites, with every state they reach
// measured in both themes at the four widths. Run by hand, never by CI:
//   REVIEW_OUT=<empty folder> npx playwright test -c playwright.review.config.ts
export default {
  ...base,
  tsconfig: "./tests/review/tsconfig.json",
  testMatch: [...base.testMatch as string[], "tests/review/*.spec.ts"],
  retries: 0,
  projects: [{ name: "review", grepInvert: /frame budget/ }],
  reporter: "line" as const,
};

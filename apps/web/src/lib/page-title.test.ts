import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "vitest";

import { setDemoTitle, setPageTitle } from "./page-title";

test("the demo prefix follows the flag, once, whichever comes first", () => {
  (globalThis as { document?: { title: string } }).document ??= { title: "" };
  setPageTitle("Budget");
  setDemoTitle(true);
  expect(document.title).toBe("Demo · Budget");
  setDemoTitle(true);
  expect(document.title).toBe("Demo · Budget");
  setPageTitle("Vendors");
  expect(document.title).toBe("Demo · Vendors");
  setDemoTitle(false);
  expect(document.title).toBe("Vendors");
});

test("no page sets document.title past the helper", () => {
  const src = join(__dirname, "..");
  const offenders = (readdirSync(src, { recursive: true }) as string[])
    .filter((file) => /\.tsx?$/.test(file) && !/\.test\.tsx?$/.test(file))
    .filter((file) => file !== join("lib", "page-title.ts"))
    .filter((file) => /document\.title\s*=[^=]/.test(readFileSync(join(src, file), "utf8")));
  expect(offenders).toEqual([]);
});

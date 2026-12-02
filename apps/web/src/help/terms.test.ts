import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { TERMS } from "./terms";

const srcDir = fileURLToPath(new URL("..", import.meta.url));
function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === "generated" ? [] : files(path);
    return /\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name) && name !== "terms.ts" ? [path] : [];
  });
}
const source = files(srcDir).map((path) => readFileSync(path, "utf8")).join("\n");

describe("glossary", () => {
  for (const [id, { term, text }] of Object.entries(TERMS)) {
    it(`${id}: has a label and a sentence of at most 240 characters`, () => {
      expect(term.trim()).not.toBe("");
      expect(text.trim()).not.toBe("");
      expect(text.length).toBeLessThanOrEqual(240);
    });
    it(`${id}: is used by a surface`, () => {
      expect(source, `unused glossary term ${id}`).toMatch(new RegExp(`["']${id}["']`));
    });
  }
});

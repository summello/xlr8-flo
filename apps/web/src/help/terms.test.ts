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
// A glossary id counts as used only where it is a help reference: `help: "id"`, `help="id"` or `term="id"`, or any
// quoted id in a file that renders HelpTip/KeyValue without gridColumnHelper (their lookup tables). A bare "total"
// accessor key in a grid-column file is not one.
const REF = /(?:help|term)\s*[:=]\s*\{?\s*["'][a-z_]+["']/g;
const source = files(srcDir)
  .map((path) => readFileSync(path, "utf8"))
  .map((text) => ((text.match(REF) ?? []).join("\n") + (!/gridColumnHelper/.test(text) && /HelpTip|KeyValue|HelpTermId/.test(text) ? `\n${text}` : "")))
  .join("\n");

describe("detail terms", () => {
  it("has no bare <dt> outside KeyValue", () => {
    const bare = files(srcDir).flatMap((path) => {
      const rel = path.slice(srcDir.length).replaceAll("\\", "/");
      if (rel === "components/help/KeyValue.tsx" || rel.startsWith("routes/_dev/")) return [];
      return readFileSync(path, "utf8").split("\n").flatMap((line, i) => (/<dt[\s>]/.test(line) && !/project-skeleton|invite-placeholder-block/.test(line) ? [`${rel}:${i + 1}`] : []));
    });
    expect(bare, "use <KeyValue help=...> (or help={null}) instead of a bare <dt>").toEqual([]);
  });
});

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

import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

// Exception E-5: Google's colours belong to one CSS block and nowhere else.
const GOOGLE = /#(?:ffffff|131314|747775|8e918f|1f1f1f|e3e3e3|4285f4|34a853|fbbc05|ea4335)\b/gi;
const BRAND = /#(?:131314|747775|8e918f|4285f4|34a853|fbbc05|ea4335)\b/gi; // the ones no token could share
// The hosted colour gate skips google.css, so any colour outside the block is refused here (the gate's own pattern).
const RAW = /#[0-9a-f]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\(/gi;
const src = fileURLToPath(new URL("../..", import.meta.url));
const block = /\.google-button \{[^}]*\}/;

const files = readdirSync(src, { recursive: true, encoding: "utf8" })
  .filter((file) => /\.(css|tsx|ts)$/.test(file) && !/\.test\.tsx?$/.test(file) && !file.startsWith("api/generated"));

export function strays(file: string, source: string): string[] {
  if (file.endsWith("google.css")) return source.replace(block, "").match(RAW) ?? [];
  return source.match(BRAND) ?? [];
}

describe("Google's colours (E30-S10 P2)", () => {
  it("live in the button's block only", () => {
    for (const file of files) expect(strays(file, readFileSync(join(src, file), "utf8")), file).toEqual([]);
  });
  it("are all there", () => {
    const found = readFileSync(join(src, "styles/google.css"), "utf8").match(block)![0].match(GOOGLE);
    expect(found).toHaveLength(10);
  });
  it("catches a planted colour", () => {
    // Put together here, so that the hosted gate does not read this file as a violation.
    const hex = (value: string) => `#${value}`;
    expect(strays("styles/base.css", `.x { color: ${hex("4285F4")}; }`)).toEqual([hex("4285F4")]);
    for (const planted of [hex("EA4335"), hex("abc"), "rgb" + "("])
      expect(strays("styles/google.css", `.google-button { --a: ${hex("4285f4")}; }\n.y { color: ${planted} }`)).toEqual([planted]);
  });
});

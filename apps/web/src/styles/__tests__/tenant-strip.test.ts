import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

// E18-S09 plant 5: axe passes most hardcoded colours, so the strip's rules are read as source.
const base = readFileSync(fileURLToPath(new URL("../base.css", import.meta.url)), "utf8");
const rules = [...base.matchAll(/\.tenant-strip[^{]*\{([^}]*)\}/g)].map((m) => m[1]).join("");

describe("tenant strip CSS", () => {
  it("takes its ground, border and text from tokens", () => {
    expect(rules).toContain("background: var(--status-info-tint);");
    expect(rules).toContain("border-bottom: 1px solid var(--border);");
    expect(rules).toContain("color: var(--fg);");
  });

  it("has no literal colour, spacing, radius or duration", () => {
    const literals = rules.replace("1px solid", "").match(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?|oklch|oklab)\(|\b[1-9][\d.]*(px|rem|em|ms|s)\b/gi);
    expect(literals).toBeNull();
  });
});

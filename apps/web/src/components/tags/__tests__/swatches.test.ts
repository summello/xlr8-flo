import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { TAG_SWATCHES, swatchLabel } from "../swatches";

const master = readFileSync(fileURLToPath(new URL("../../../../../../design-system/MASTER.md", import.meta.url)), "utf8");

describe("tag swatches", () => {
  it("match MASTER §2.4's table rows, in order", () => {
    const start = master.indexOf("### 2.4 Tags");
    const block = master.slice(start, master.indexOf("### 2.5 Money", start));
    const ids = block
      .split("\n")
      .filter((line) => line.startsWith("|"))
      .map((line) => /^\|\s*`([a-z]+)`/.exec(line)?.[1])
      .filter((id): id is string => id !== undefined);
    expect([...TAG_SWATCHES]).toEqual(ids);
  });

  it("labels a swatch with a capital", () => {
    expect(swatchLabel("magenta")).toBe("Magenta");
  });
});

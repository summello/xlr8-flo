import { readFileSync, readdirSync } from "node:fs";

import { describe, expect, it } from "vitest";

import { requiredTagErrors } from "../required";

describe("requiredTagErrors", () => {
  const problem = {
    checks: { problem: "required_tags_missing" },
    errors: [{ field: "tags.g1", message: "Choose a Risk Tier." }, { field: "tags", message: "Choose a Secret Group." }],
  };

  it("lists named groups and words the unreadable one generically", () => {
    const found = requiredTagErrors(problem, "purchase_order")!;
    expect(found.summary).toBe("This purchase order cannot be submitted yet.");
    expect([...found.groups]).toEqual([["g1", "Choose a Risk Tier."]]);
    expect(found.hidden).toBe("A required label you cannot see is missing. Ask an administrator.");
  });

  it("is null for any other problem", () => {
    expect(requiredTagErrors({ checks: { problem: "stale_version" } }, "project")).toBeNull();
    expect(requiredTagErrors(undefined, "project")).toBeNull();
  });
});

const NOT_A_TOKEN = /#[0-9a-fA-F]{3,8}\b|\b(rgba?|hsla?|oklch)\(|\d(\.\d+)?px\b/;

describe("tag surfaces use tokens only", () => {
  const files = [
    ...readdirSync(new URL("..", import.meta.url)).filter(f => f.endsWith(".tsx")).map(f => `../${f}`),
    "../../../styles/tags.css",
  ];
  it.each(files)("%s", file => {
    expect(readFileSync(new URL(file, import.meta.url), "utf8")).not.toMatch(NOT_A_TOKEN);
  });
});

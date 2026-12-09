import { describe, expect, it } from "vitest";
import { checkDraft, filterLabels, filterQuery, type Dimension } from "./filters";

const dimensions: Dimension[] = [
  { id: "fs", name: "Funding Source", selection: "multi", tags: [{ id: "grant", name: "Grant", retired: false, swatch: "teal" }, { id: "loan", name: "Loan", retired: false, swatch: "teal" }] },
  { id: "risk", name: "Risk Tier", selection: "single", tags: [{ id: "high", name: "High", retired: false, swatch: "teal" }] },
];
const view = { grain: "month", period: "ytd" } as const;

describe("report filters", () => {
  it("refuses tags beside (No value) in one group, per group", () => {
    expect(checkDraft({ tags: ["grant", "high"], noValue: ["fs", "risk"] }, dimensions).map(p => p.groupId)).toEqual(["fs", "risk"]);
    expect(checkDraft({ tags: ["grant"], noValue: ["risk"] }, dimensions)).toEqual([]);
  });

  it("refuses more than 10 tags or 5 (No value) groups", () => {
    const many = (n: number) => Array.from({ length: n }, (_, i) => `x${i}`);
    expect(checkDraft({ tags: many(10), noValue: many(5) }, dimensions)).toEqual([]);
    for (const draft of [{ tags: many(11), noValue: [] }, { tags: [], noValue: many(6) }])
      expect(checkDraft(draft, dimensions)).toEqual([{ groupId: null, message: "Choose at most 10 tags and 5 (No value) groups." }]);
  });

  it("names tags with their group and lists unknown ids", () => {
    expect(filterLabels({ ...view, tags: ["grant", "loan", "gone"], noValue: ["risk", "lost"] }, dimensions))
      .toEqual({ applied: ["Funding Source: Grant, Loan", "Risk Tier: (No value)"], unknown: ["gone", "lost"] });
  });

  it("sends nothing for a project and no empty lists", () => {
    const filtered = { ...view, tags: ["grant"], noValue: [] };
    expect(filterQuery({ kind: "project", id: "p" }, filtered)).toStrictEqual({});
    expect(filterQuery({ kind: "mine" }, filtered)).toStrictEqual({ tag: ["grant"] });
  });
});

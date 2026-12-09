import { describe, expect, it } from "vitest";
import { isHomeCard, sameCard, scopeHref } from "./home";
import { isReportView, reportViewHref, type ReportView } from "./views";

const id = "66666666-6666-4666-8666-666666666666";
const figures = (scope: unknown) => ({ id: "a", name: "Card", card: "figures", scope });

describe("home cards", () => {
  it("accepts the four scope kinds and a saved view", () => {
    for (const scope of [{ kind: "organization" }, { kind: "mine" }, { kind: "unit", id }, { kind: "project", id }]) expect(isHomeCard(figures(scope))).toBe(true);
    expect(isHomeCard({ id: "a", name: "x".repeat(120), card: "view", viewId: "v" })).toBe(true);
  });

  it.each([
    ["missing name", { id: "a", card: "figures", scope: { kind: "mine" } }],
    ["121-character name", { ...figures({ kind: "mine" }), name: "x".repeat(121) }],
    ["organisation with an id", figures({ kind: "organization", id })],
    ["mine with an id", figures({ kind: "mine", id })],
    ["unit id outside the UUID class", figures({ kind: "unit", id: "../x" })],
    ["unknown card", { id: "a", name: "Card", card: "href", href: "https://example.test" }],
    ["view without a viewId", { id: "a", name: "Card", card: "view", viewId: "" }],
    ["not an object", null],
  ])("rejects %s", (_, value) => expect(isHomeCard(value)).toBe(false));

  it("builds every href from the scope", () => {
    expect(scopeHref({ kind: "organization" })).toBe("/reporting");
    expect(scopeHref({ kind: "mine" })).toBe("/reporting/mine");
    expect(scopeHref({ kind: "unit", id })).toBe(`/reporting/units/${id}`);
    expect(scopeHref({ kind: "project", id })).toBe(`/reporting/projects/${id}`);
  });

  it("treats the same scope or the same saved view as a duplicate", () => {
    const unit = { id: "a", name: "A", card: "figures", scope: { kind: "unit", id } } as const;
    expect(sameCard(unit, { ...unit, id: "b", name: "B" })).toBe(true);
    expect(sameCard(unit, { ...unit, scope: { kind: "project", id } })).toBe(false);
    expect(sameCard({ id: "a", name: "A", card: "view", viewId: "v" }, { id: "b", name: "B", card: "view", viewId: "w" })).toBe(false);
  });

  it("accepts a saved view of your projects, never with an id", () => {
    const view: ReportView = { id: "v", name: "Mine", target: { kind: "mine" }, grain: "month", period: "ytd" };
    expect(isReportView(view)).toBe(true);
    expect(isReportView({ ...view, target: { kind: "mine", id } })).toBe(false);
    expect(reportViewHref(view)).toBe("/reporting/mine?grain=month&period=ytd");
  });
});

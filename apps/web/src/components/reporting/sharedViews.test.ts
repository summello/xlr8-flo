import { describe, expect, it } from "vitest";
import { bodyFor, toReportView, type SharedView } from "./sharedViewsApi";

const unit = "66666666-6666-4666-8666-666666666666";
const project = "88888888-8888-4888-8888-888888888888";
const served = (changes: Record<string, unknown> = {}) =>
  ({ id: "v1", name: "Board pack", unit_id: null, project_id: null, grain: "month", period: "ytd", from_date: null, to_date: null, status: "published", version: 1, tag_ids: [], no_value_ids: [], ...changes }) as unknown as SharedView;

describe("toReportView", () => {
  it("maps the three targets and a range", () => {
    expect(toReportView(served())).toEqual({ id: "v1", name: "Board pack", target: { kind: "organization" }, grain: "month", period: "ytd" });
    expect(toReportView(served({ unit_id: unit }))?.target).toEqual({ kind: "unit", id: unit });
    expect(toReportView(served({ project_id: project }))?.target).toEqual({ kind: "project", id: project });
    expect(toReportView(served({ period: "range", from_date: "2026-04-01", to_date: "2026-06-30" }))).toMatchObject({ from: "2026-04-01", to: "2026-06-30" });
  });

  it("maps the label filters", () => {
    expect(toReportView(served({ tag_ids: [unit], no_value_ids: [project] }))).toMatchObject({ tags: [unit], noValue: [project] });
  });

  it.each([{ grain: "range" }, { period: "life" }, { unit_id: unit, project_id: project }, { from_date: "2026-04-01" }])("drops %o", (changes) => {
    expect(toReportView(served(changes))).toBeNull();
  });
});

describe("bodyFor", () => {
  const empty = { unit_id: null, project_id: null, from_date: null, to_date: null, tag_ids: [], no_value_ids: [] };

  it("names the id that matches the target and never a cursor", () => {
    const view = { grain: "quarter", period: "ytd", from: "2026-04-01", to: "2026-06-30", cursor: "page-2" } as const;
    const base = { name: "n", grain: "quarter", period: "ytd", ...empty };
    expect(bodyFor("n", { kind: "organization" }, view)).toStrictEqual(base);
    expect(bodyFor("n", { kind: "unit", id: unit }, view)).toStrictEqual({ ...base, unit_id: unit });
    expect(bodyFor("n", { kind: "project", id: project }, view)).toStrictEqual({ ...base, project_id: project });
  });

  it("sends the label filters, and none for a project", () => {
    const view = { grain: "month", period: "ytd", tags: [unit], noValue: [project] } as const;
    const filtered = { ...view, tags: [...view.tags], noValue: [...view.noValue] };
    expect(bodyFor("n", { kind: "organization" }, filtered)).toMatchObject({ tag_ids: [unit], no_value_ids: [project] });
    expect(bodyFor("n", { kind: "project", id: project }, filtered)).toMatchObject({ tag_ids: [], no_value_ids: [] });
  });

  it("carries dates only for a range", () => {
    expect(bodyFor("n", { kind: "organization" }, { grain: "week", period: "range", from: "2026-04-01", to: "2026-06-30" })).toStrictEqual({ name: "n", grain: "week", period: "range", ...empty, from_date: "2026-04-01", to_date: "2026-06-30" });
  });
});

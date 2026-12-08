import { afterEach, describe, expect, it, vi } from "vitest";

import { apiClient } from "../../api/client";
import { isReportView, loadReportViews, reportViewHref, type ReportView } from "./views";

const uuid = "66666666-6666-4666-8666-666666666666";
const org: ReportView = { id: "a", name: "Org", target: { kind: "organization" }, grain: "month", period: "fiscal_year" };
const unit: ReportView = { ...org, target: { kind: "unit", id: uuid }, grain: "quarter", period: "ytd" };
const project: ReportView = { ...org, target: { kind: "project", id: uuid }, period: "range", from: "2026-04-01", to: "2026-06-30" };

afterEach(() => vi.restoreAllMocks());

describe("saved report views", () => {
  it("accepts one view per target kind", () => {
    for (const view of [org, unit, project]) expect(isReportView(view)).toBe(true);
  });

  it.each<[string, unknown]>([
    ["path traversal id", { ...org, target: { kind: "unit", id: "../../admin" } }],
    ["short id", { ...org, target: { kind: "unit", id: uuid.slice(1) } }],
    ["organisation with an id", { ...org, target: { kind: "organization", id: uuid } }],
    ["unknown grain", { ...org, grain: "day" }],
    ["unknown period", { ...org, period: "life" }],
    ["from outside a range", { ...org, from: "2026-04-01" }],
    ["badly formed date", { ...project, to: "07/12/2026" }],
    ["missing name", { ...org, name: undefined }],
    ["empty name", { ...org, name: "" }],
    ["11 tags", { ...unit, tags: Array(11).fill(uuid) }],
    ["6 no-value groups", { ...unit, noValue: Array(6).fill(uuid) }],
    ["a non-id tag", { ...unit, tags: ["x"] }],
    ["tags on a project", { ...project, tags: [uuid] }],
  ])("rejects %s", (_, value) => expect(isReportView(value)).toBe(false));

  it("keeps a filtered unit view and writes its filters", () => {
    const filtered: ReportView = { ...unit, tags: [uuid], noValue: [uuid] };
    expect(isReportView(filtered)).toBe(true);
    expect(reportViewHref(filtered)).toBe(`/reporting/units/${uuid}?grain=quarter&period=ytd&tag=${uuid}&no_value=${uuid}`);
  });

  it("builds the href from the target and never carries a cursor", () => {
    expect(reportViewHref(org)).toBe("/reporting?grain=month&period=fiscal_year");
    expect(reportViewHref(unit)).toBe(`/reporting/units/${uuid}?grain=quarter&period=ytd`);
    expect(reportViewHref({ ...project, cursor: "page-2" } as ReportView)).toBe(`/reporting/projects/${uuid}?grain=month&period=range&from=2026-04-01&to=2026-06-30`);
  });

  it("drops only the malformed view, and reports a failed load as null", async () => {
    const get = vi.spyOn(apiClient, "GET").mockResolvedValueOnce({ data: { preferences: { views: [org, { ...org, name: 7 }, unit] } } } as never);
    expect(await loadReportViews()).toEqual([org, unit]);
    get.mockRejectedValueOnce(new Error("offline"));
    expect(await loadReportViews()).toBeNull();
  });
});

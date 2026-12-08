import { describe, expect, it } from "vitest";
import { formatDate, formatDateTime, formatMonth } from "../../lib/format";
import { GRAINS, PERIODS, bucketDates, bucketLabel, exportQuery, freshness, readView, series, writeView, type ChartPeriod, type Grain, type TimeBucket } from "./model";

const bucket: TimeBucket = { starts_on: "2026-04-01", ends_on: "2026-04-30", fiscal_year: 2027, number: 1, allocated: "0.0000", reserved: "0.0000", committed: "0.0000", actual: "0.0000", available: "0.0000" };

describe("reporting model", () => {
  it("labels a bucket for every grain", () => {
    expect(bucketLabel("year", bucket)).toBe("FY2027");
    expect(bucketLabel("quarter", bucket)).toBe("FY2027 Q1");
    expect(bucketLabel("fiscal_period", bucket)).toBe("FY2027 P1");
    expect(bucketLabel("month", bucket)).toBe(formatMonth("2026-04-01"));
    expect(bucketLabel("week", { ...bucket, number: 27 })).toBe("Week 27");
    expect(bucketLabel("range", bucket)).toBe("Whole period");
    expect(bucketDates(bucket)).toBe(`${formatDate("2026-04-01")} – ${formatDate("2026-04-30")}`);
    expect(bucketDates({ ...bucket, starts_on: null })).toBe(`Up to ${formatDate("2026-04-30")}`);
    expect(series("allocated")).toBe(1);
    expect(series("available")).toBe(5);
  });

  const at = "2026-12-07T06:00:00Z";
  const summary = { summary: "ledger_day" as const, as_of: at, refreshed_at: at, last_attempt_at: at };
  const asOf = `As of ${formatDateTime(at)}.`;
  it.each([
    ["current", "ok", "current", asOf],
    ["stale", "ok", "stale", `${asOf} Newer entries exist; an update is coming.`],
    ["current", "failed", "failed", `${asOf} The last refresh failed, so these figures are from that time.`],
    ["stale", "failed", "failed", `${asOf} The last refresh failed, so these figures are from that time.`],
    ["never", null, "never", "Figures appear after the first summary refresh."],
  ] as const)("freshness %s/%s", (status, last_attempt, tone, text) => {
    expect(freshness({ ...summary, status, last_attempt })).toEqual({ tone, text });
  });

  it("reads and writes the view", () => {
    expect(readView("")).toEqual({ grain: "month", period: "fiscal_year" });
    expect(readView("?grain=day&period=life")).toEqual({ grain: "month", period: "fiscal_year" });
    for (const grain of Object.keys(GRAINS) as Grain[]) for (const period of Object.keys(PERIODS) as ChartPeriod[]) {
      const view = { grain, period, from: "2026-04-01", to: "2026-05-01", cursor: "next" };
      const written = writeView(view);
      expect(written.includes("from=")).toBe(period === "range");
      expect(written.includes("to=")).toBe(period === "range");
      expect(readView(written)).toEqual(period === "range" ? view : { grain, period, cursor: "next" });
    }
  });
});

describe("label filters in the view", () => {
  const a = "aaaaaaaa-0000-4000-8000-000000000001", b = "bbbbbbbb-0000-4000-8000-000000000002";

  it("round trips, sorted, de-duplicated and only ids", () => {
    const view = readView(`?tag=${b}&tag=${a}&tag=${b}&tag=x&no_value=${a}&by=${b}`);
    expect(view).toStrictEqual({ grain: "month", period: "fiscal_year", tags: [a, b], noValue: [a], by: b });
    expect(writeView({ ...view, cursor: "c" })).toBe(`?grain=month&period=fiscal_year&tag=${a}&tag=${b}&no_value=${a}&by=${b}&cursor=c`);
    expect(readView("")).toStrictEqual({ grain: "month", period: "fiscal_year" });
  });

  it("exports the filters, never for a project and never empty", () => {
    const prefs = { locale: "en-GB", timeZone: "UTC" };
    const view = { grain: "month", period: "ytd", tags: [a], noValue: [b] } as const;
    const filtered = { ...view, tags: [...view.tags], noValue: [...view.noValue] };
    expect(exportQuery({ kind: "organization" }, filtered, "pdf", prefs)).toMatchObject({ tag: [a], no_value: [b] });
    for (const out of [exportQuery({ kind: "project", id: "p" }, filtered, "pdf", prefs), exportQuery({ kind: "organization" }, { grain: "month", period: "ytd", tags: [] }, "pdf", prefs)]) {
      expect(out).not.toHaveProperty("tag");
      expect(out).not.toHaveProperty("no_value");
    }
  });
});

describe("export query", () => {
  const prefs = { locale: "en-GB", timeZone: "Asia/Kolkata" };
  const view = { grain: "quarter", period: "range", from: "2026-04-01", to: "2026-09-30", cursor: "page-2" } as const;

  it("carries the target and the page's filters, never the cursor", () => {
    expect(exportQuery({ kind: "organization" }, view, "pdf", prefs)).toStrictEqual({ format: "pdf", grain: "quarter", period: "range", from: "2026-04-01", to: "2026-09-30", time_zone: "Asia/Kolkata", decimal_mark: ".", group_mark: "," });
    expect(exportQuery({ kind: "unit", id: "u" }, view, "html", prefs)).toMatchObject({ unit_id: "u", format: "html" });
    expect(exportQuery({ kind: "project", id: "p" }, view, "xlsx", prefs)).toMatchObject({ project_id: "p" });
    const monthly = exportQuery({ kind: "organization" }, { ...view, period: "fiscal_year" }, "pdf", prefs);
    expect(monthly).not.toHaveProperty("from");
    expect(monthly).not.toHaveProperty("to");
    expect(monthly).not.toHaveProperty("cursor");
  });

  it("sends the reader's marks, falling back outside the allowed set", () => {
    const marks = (locale: string) => {
      const { decimal_mark, group_mark } = exportQuery({ kind: "organization" }, view, "pdf", { ...prefs, locale });
      return [decimal_mark, group_mark];
    };
    expect(marks("de-DE")).toEqual([",", "."]);
    expect(marks("fr-FR")).toEqual([",", "\u202f"]);
    expect(marks("ar-EG")).toEqual([".", ","]);
  });

  it("uses the browser's zone when none is chosen", () => {
    expect(exportQuery({ kind: "organization" }, view, "pdf", { locale: null, timeZone: null }).time_zone).toBe(Intl.DateTimeFormat().resolvedOptions().timeZone);
  });
});

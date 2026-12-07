import { describe, expect, it } from "vitest";
import { formatDate, formatDateTime, formatMonth } from "../../lib/format";
import { GRAINS, PERIODS, bucketDates, bucketLabel, freshness, readView, series, writeView, type ChartPeriod, type Grain, type TimeBucket } from "./model";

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

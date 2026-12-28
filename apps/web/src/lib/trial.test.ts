import { describe, expect, it } from "vitest";

import { daysLeft, megabytes } from "./trial";

describe("daysLeft (E30-S10 P3)", () => {
  const ends = "2026-12-20T02:00:00Z";
  it("counts calendar days in the person's zone, not 24-hour spans", () => {
    // 02:00 UTC on the 20th is still the 19th in New York and already the 20th in Auckland.
    const now = new Date("2026-12-06T12:00:00Z");
    expect(daysLeft(ends, now, "America/New_York")).toBe(13);
    expect(daysLeft(ends, now, "Pacific/Auckland")).toBe(13);
    expect(daysLeft(ends, now, "UTC")).toBe(14);
  });
  it("is 0 on the last day and stays 0 once the end has passed", () => {
    expect(daysLeft(ends, new Date("2026-12-20T00:00:00Z"), "UTC")).toBe(0);
    expect(daysLeft(ends, new Date("2026-12-23T00:00:00Z"), "UTC")).toBe(0);
  });
  it("falls back to the browser's zone for a zone it does not know", () => {
    expect(() => daysLeft(ends, new Date(), "Not/AZone")).not.toThrow();
  });
  it("shows storage in MB", () => expect(megabytes(100_000_000)).toBe(100));
});

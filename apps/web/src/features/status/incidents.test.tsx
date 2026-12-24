import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { STATUS } from "../../components/status/map";
import { Incidents, type Incident } from "./StatusPage";
import shipped from "./incidents.json";

const KEYS = ["id", "title", "status", "started_at", "affects_customer_data", "confirmed_at", "notified_at", "updates"];
const isTime = (value: unknown) =>
  typeof value === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?Z$/.test(value) && !Number.isNaN(Date.parse(value));
const isText = (value: unknown) => typeof value === "string" && value.trim() !== "";

/** The gate on the shipped file: a typo fails here, before it reaches production. */
function problems(file: unknown): string[] {
  if (!Array.isArray(file)) return ["file is not a list"];
  const found: string[] = [];
  const ids = new Set<unknown>();
  file.forEach((entry: Record<string, unknown>, index) => {
    const fail = (what: string) => found.push(`#${index}: ${what}`);
    for (const key of KEYS) if (!(key in entry)) fail(`missing ${key}`);
    for (const key of Object.keys(entry)) if (!KEYS.includes(key)) fail(`unknown key ${key}`);
    if (!isText(entry.id) || ids.has(entry.id)) fail("id must be unique text");
    ids.add(entry.id);
    if (!isText(entry.title)) fail("title must be text");
    if (typeof entry.status !== "string" || !Object.hasOwn(STATUS.incident, entry.status)) fail("unknown status");
    if (!isTime(entry.started_at)) fail("started_at is not ISO 8601 UTC");
    if (typeof entry.affects_customer_data !== "boolean") fail("affects_customer_data must be true or false");
    for (const key of ["confirmed_at", "notified_at"]) if (entry[key] !== null && !isTime(entry[key])) fail(`${key} is not null or ISO 8601 UTC`);
    if (entry.affects_customer_data === true && !entry.confirmed_at) fail("affects customer data without confirmed_at");
    if (entry.affects_customer_data === true && entry.status === "resolved" && !entry.notified_at) fail("resolved without notified_at");
    const updates = entry.updates;
    if (!Array.isArray(updates) || !updates.every((u: { at?: unknown; text?: unknown }) => isTime(u.at) && isText(u.text))) fail("updates need at and text");
  });
  return found;
}

const base: Incident = {
  id: "a", title: "Sign-in errors", status: "investigating", started_at: "2026-12-10T08:00:00Z",
  affects_customer_data: false, confirmed_at: null, notified_at: null,
  updates: [{ at: "2026-12-10T08:05:00Z", text: "We are looking." }],
};
const resolved: Incident = { ...base, id: "b", title: "Slow reports", status: "resolved", started_at: "2026-12-12T08:00:00Z" };
const now = Date.parse("2026-12-15T00:00:00Z");

describe("incidents.json shape", () => {
  it("accepts the shipped file and the fixtures", () => {
    expect(problems(shipped)).toEqual([]);
    expect(problems([base, resolved])).toEqual([]);
  });

  it.each([
    ["no title", { ...base, title: undefined }],
    ["unknown status", { ...base, status: "fixed" }],
    ["local time", { ...base, started_at: "2026-12-10 08:00" }],
    ["unknown key", { ...base, notifed_at: null }],
    ["customer data, not confirmed", { ...base, affects_customer_data: true }],
    ["resolved, nobody told", { ...base, status: "resolved", affects_customer_data: true, confirmed_at: base.started_at }],
    ["empty update", { ...base, updates: [{ at: base.started_at, text: "" }] }],
  ])("rejects %s", (_name, entry) => {
    expect(problems([JSON.parse(JSON.stringify(entry))])).not.toEqual([]);
  });

  it("rejects a repeated id", () => {
    expect(problems([base, base])).not.toEqual([]);
  });
});

describe("Incidents", () => {
  const html = (incidents: Incident[]) => renderToStaticMarkup(<Incidents incidents={incidents} now={now} />);

  it("says when there are none", () => {
    expect(html([])).toContain("No incidents reported.");
  });

  it("puts open above past and newest first, without the private fields", () => {
    const older = { ...base, id: "c", title: "Older open", started_at: "2026-12-01T00:00:00Z" };
    const confirmed = { ...base, affects_customer_data: true, confirmed_at: "2026-12-11T01:02:00Z" };
    const markup = html([resolved, older, confirmed]);
    const order = ["Sign-in errors", "Older open", "Past incidents", "Slow reports"].map((text) => markup.indexOf(text));
    expect(order).toEqual([...order].sort((a, b) => a - b));
    expect(order).not.toContain(-1);
    expect(markup).not.toContain("2026-12-11T01:02");
  });

  it("drops a resolved incident closed more than 90 days ago", () => {
    const old: Incident = { ...resolved, started_at: "2026-09-01T00:00:00Z", updates: [{ at: "2026-09-02T00:00:00Z", text: "Fixed." }] };
    expect(html([old])).toContain("No incidents reported.");
    expect(html([{ ...old, updates: [{ at: "2026-09-20T00:00:00Z", text: "Fixed." }] }])).toContain("Slow reports");
  });
});

import { describe, expect, it } from "vitest";
import { fromDefault, toWire, type FormField } from "./wire";

const field = (field_type: string, extra: Partial<FormField> = {}): FormField => ({
  key: "k", label: "K", help_text: "h", field_type, required: false, validation: {}, default_value: null,
  editable: true, computed: false, masked: false, ...extra,
});

describe("toWire", () => {
  it("leaves the key out for an empty control", () => {
    expect(toWire(field("text"), "  ", "USD")).toBeUndefined();
    expect(toWire(field("multi_select"), [], "USD")).toBeUndefined();
  });
  it("sends money as an object, never a bare string", () => {
    expect(toWire(field("money"), "12.50", "USD")).toEqual({ amount: "12.50", currency: "USD" });
    expect(toWire(field("money", { validation: { currency: "EUR" } }), "1", "USD")).toEqual({ amount: "1", currency: "EUR" });
  });
  it("sends booleans, lists and text", () => {
    expect(toWire(field("boolean"), "true", null)).toBe(true);
    expect(toWire(field("boolean"), "false", null)).toBe(false);
    expect(toWire(field("multi_select"), ["A", "B"], null)).toEqual(["A", "B"]);
    expect(toWire(field("text"), " x ", null)).toBe("x");
  });
  it("gives a datetime the offset the browser reports for that instant", () => {
    const local = "2026-06-15T10:30";
    const minutes = -new Date(local).getTimezoneOffset();
    const sign = minutes < 0 ? "-" : "+";
    const text = `${sign}${String(Math.trunc(Math.abs(minutes) / 60)).padStart(2, "0")}:${String(Math.abs(minutes) % 60).padStart(2, "0")}`;
    expect(toWire(field("datetime"), local, null)).toBe(`2026-06-15T10:30:00${text}`);
    expect(toWire(field("datetime"), local, null)).toMatch(/^2026-06-15T10:30:00[+-]\d\d:\d\d$/);
  });
});

describe("fromDefault", () => {
  it("shapes a stored default for its control", () => {
    expect(fromDefault(field("text", { default_value: "d" }))).toBe("d");
    expect(fromDefault(field("boolean", { default_value: true }))).toBe("true");
    expect(fromDefault(field("multi_select", { default_value: ["A"] }))).toEqual(["A"]);
    expect(fromDefault(field("money", { default_value: { amount: "5.00", currency: "USD" } }))).toBe("5.00");
    expect(fromDefault(field("multi_select"))).toEqual([]);
  });
});

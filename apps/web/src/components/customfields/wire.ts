import type { components } from "../../api/generated/schema";

export type FormField = components["schemas"]["FormField"];
type Json = components["schemas"]["JsonValue"];
export const customFieldId = (key: string) => `project-cf-${key}`;
export type Option = { code: string; label: string; retired?: boolean };

export function options(field: FormField): Option[] {
  return Array.isArray(field.validation.options) ? field.validation.options as Option[] : [];
}

const pad = (n: number) => String(Math.abs(n)).padStart(2, "0");

/** `datetime-local` text as `YYYY-MM-DDTHH:MM:00±HH:MM`, with the offset the browser reports for that instant. */
function withOffset(local: string): string {
  const offset = -new Date(local).getTimezoneOffset();
  return `${local.slice(0, 16)}:00${offset < 0 ? "-" : "+"}${pad(Math.trunc(Math.abs(offset) / 60))}:${pad(Math.abs(offset) % 60)}`;
}

/** The value one control holds as the API wants it; `undefined` leaves the key out. */
export function toWire(field: FormField, input: string | string[], currency: string | null): Json | undefined {
  if (typeof input === "string" ? input.trim() === "" : input.length === 0) return undefined;
  switch (field.field_type) {
    case "money": return { amount: String(input).trim(), currency: (field.validation.currency as string | undefined) ?? currency };
    case "boolean": return input === "true";
    case "multi_select": return Array.isArray(input) ? input : [input];
    case "datetime": return withOffset(String(input));
    default: return String(input).trim();
  }
}

/** A stored default as the control holds it. */
export function fromDefault(field: FormField): string | string[] {
  const value = field.default_value;
  if (value === null || value === undefined) return field.field_type === "multi_select" ? [] : "";
  if (field.field_type === "money" && typeof value === "object" && !Array.isArray(value)) return String((value as { amount?: unknown }).amount ?? "");
  if (field.field_type === "datetime") return String(value).slice(0, 16);
  return Array.isArray(value) ? value.map(String) : String(value);
}

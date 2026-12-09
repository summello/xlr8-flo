import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";

import { afterEach, describe, expect, it, vi } from "vitest";

import { formatDate, formatDateTime, formatNumber } from "./format";
import { formatMoney } from "./money";
import { setFormatPreferences } from "./preferences";
import { syncThemePreference, THEME_STORAGE_KEY } from "./theme";

afterEach(() => setFormatPreferences({}));

describe("format.ts follows the stored preferences", () => {
  it("renders an instant in the person's zone, and date-only values never shift", () => {
    setFormatPreferences({ locale: "en-GB", timeZone: "Asia/Kolkata" });
    expect(formatDate("2026-10-23T23:30:00Z")).toBe("24 Oct 2026");
    expect(formatDate("2026-10-23")).toBe("23 Oct 2026");
    setFormatPreferences({ locale: "en-GB", timeZone: "America/New_York" });
    expect(formatDate("2026-10-23T23:30:00Z")).toBe("23 Oct 2026");
    expect(formatDate("2026-10-23")).toBe("23 Oct 2026");
    expect(formatDateTime(new Date("2026-10-23T23:30:00Z"))).toContain("19:30");
  });

  it("renders nothing as a dash and keeps an unparsable string", () => {
    expect([null, undefined, ""].map(formatDate)).toEqual(["—", "—", "—"]);
    expect(formatDate("not a date")).toBe("not a date");
  });

  it("groups numbers and money by the stored locale", () => {
    setFormatPreferences({ locale: "de-DE" });
    expect(formatNumber(1234567.5)).toBe("1.234.567,5");
    expect(formatMoney("1234.5", "EUR")).toBe("1.234,50");
    setFormatPreferences({});
    expect(formatMoney("1234.5", "EUR", "en-US")).toBe("1,234.50");
  });
});

describe("theme sync", () => {
  it("ignores a /me response without a valid theme", () => {
    const set = vi.fn();
    const root = { removeAttribute: vi.fn(), setAttribute: set };
    const storage = { getItem: () => "light", removeItem: vi.fn(), setItem: vi.fn() };
    syncThemePreference(undefined as never, root, storage);
    expect(set).not.toHaveBeenCalled();
    expect(storage.setItem).not.toHaveBeenCalled();
  });

  it("applies a server theme that differs from local storage and writes it back", () => {
    const values = new Map<string, string>([[THEME_STORAGE_KEY, "light"]]);
    const storage = {
      getItem: (k: string) => values.get(k) ?? null,
      removeItem: (k: string) => void values.delete(k),
      setItem: (k: string, v: string) => void values.set(k, v),
    };
    const attributes = new Map<string, string>();
    const root = {
      removeAttribute: (n: string) => void attributes.delete(n),
      setAttribute: (n: string, v: string) => void attributes.set(n, v),
    };
    syncThemePreference("dark", root, storage);
    expect(values.get(THEME_STORAGE_KEY)).toBe("dark");
    expect(attributes.get("data-theme")).toBe("dark"); // the data-theme contract of lib/theme.ts
    const spy = vi.spyOn(root, "setAttribute");
    syncThemePreference("dark", root, storage);
    expect(spy).not.toHaveBeenCalled();
  });
});

// UX-007 gate: locale-sensitive formatting goes through lib/format.ts.
const FORBIDDEN = [/Intl\.DateTimeFormat\(undefined/, /\.toLocaleString\(/, /\.toLocaleDateString\(/, /\.toLocaleTimeString\(/];

export function violations(files: Iterable<[string, string]>): string[] {
  const found: string[] = [];
  for (const [name, text] of files) {
    if (/(^|[\\/])(lib[\\/]format\.ts|routes[\\/]_dev[\\/])/.test(name) || /\.(test|e2e)\.[tj]sx?$/.test(name)) continue;
    for (const pattern of FORBIDDEN) if (pattern.test(text)) found.push(`${name}: ${pattern}`);
  }
  return found;
}

function* sources(dir: string): Generator<[string, string]> {
  for (const entry of readdirSync(dir)) {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) {
      if (entry !== "generated" && entry !== "node_modules") yield* sources(path);
    } else if (/\.tsx?$/.test(entry)) {
      yield [relative(root, path).split(sep).join("/"), readFileSync(path, "utf8")];
    }
  }
}

const root = fileURLToPath(new URL("..", import.meta.url));

describe("static formatting gate", () => {
  it("finds no ad-hoc locale formatting outside lib/format.ts", () => {
    expect(violations(sources(root))).toEqual([]);
  });

  it.each([
    "new Intl.DateTimeFormat(undefined, {})",
    "new Date(x).toLocaleString()",
    "d.toLocaleDateString('en-GB')",
    "d.toLocaleTimeString()",
  ])("fails on a planted violation: %s", (code) => {
    expect(violations([["routes/x.tsx", code]])).not.toEqual([]);
    expect(violations([["lib/format.ts", code]])).toEqual([]);
    expect(violations([["routes/_dev/x.tsx", code]])).toEqual([]);
  });
});

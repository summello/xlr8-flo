import { readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { ALL_ROUTES, pathPattern } from "./route-paths";

// E30-S07 P2: coverage of the UI review is counted, not claimed.
const read = (path: string) => readFileSync(fileURLToPath(new URL(path, import.meta.url)), "utf8");
const src = fileURLToPath(new URL("../", import.meta.url));
const report = read("../../../../docs/design/ui-review-m7.md");
const root = read("./__root.tsx");

const rowless = (routes: readonly string[], text: string) =>
  routes.filter((route) => !route.startsWith("/_dev/") && !text.includes(`\n| \`${route}\` |`));

type Cells = Record<string, string[]>;
type Matrix = { widths: number[]; states: string[]; routes: Record<string, Record<string, Cells | string>> };
const THEMES = ["light", "dark"];
const STATES = ["normal", "loading", "empty", "error", "partial", "read-only"];
const WIDTHS = [375, 768, 1024, 1440];
// Written by tests/review/matrix.mjs from a capture (playwright.review.config.ts), never by hand.
const matrix = JSON.parse(read("../../../../docs/design/ui-review-m7.matrix.json")) as Matrix;

/** Every screen, in every state it has, measured in both themes at all four widths; or why it has no such state. */
function unmeasured(routes: readonly string[], { widths, routes: seen }: Matrix): string[] {
  if (String(widths) !== String(WIDTHS)) return [`widths ${widths}`];
  return routes.filter((route) => !route.startsWith("/_dev/")).flatMap((route) => {
    const states = seen[route] ?? {};
    return [...new Set([...STATES, ...Object.keys(states)])].flatMap((state) => {
      const cells = states[state];
      if (typeof cells === "string" && cells.trim() !== "" && STATES.includes(state)) return [];
      return THEMES.flatMap((theme) => WIDTHS.filter((_, i) => typeof cells !== "object" || !cells[theme]?.[i]).map((width) => `${route} ${state} ${theme} ${width}`));
    });
  });
}

/** Cells that are neither clean nor only short of a 44 px target ("small", which the report accounts for). */
function faults({ widths, routes }: Matrix): string[] {
  return Object.entries(routes).flatMap(([route, states]) => Object.entries(states).flatMap(([state, cells]) => typeof cells === "string" ? []
    : Object.entries(cells).flatMap(([theme, row]) => row.flatMap((cell, i) => cell === "ok" || cell === "small" ? [] : [`${route} ${state} ${theme} ${widths[i]}: ${cell}`]))));
}

/** Path literals and anchored path patterns __root.tsx compares against, that ALL_ROUTES does not hold. */
function strays(code: string): string[] {
  const literal = /(?:[=!]==\s*|\.(?:includes|startsWith|endsWith)\(\s*)["'](\/[^"']*)["']/g;
  const reversed = /["'](\/[^"']*)["']\s*[=!]==/g;
  // "/api/..." is the server's address space, not a screen.
  const literals = [...code.matchAll(literal), ...code.matchAll(reversed)].map((m) => m[1]!)
    .filter((path) => !path.startsWith("/api/"))
    .filter((path) => !ALL_ROUTES.some((route) => route === path || pathPattern(route).test(path)));
  // GATED_PATH switches a module off; it names no screen of its own.
  const patterns = [...code.matchAll(/\/\^\\\/[^\n]*?\/[a-z]*(?=[.;),])/g)].map((m) => m[0])
    .filter((pattern) => pattern !== String(/^\/assets(\/|$)/));
  return [...literals, ...patterns];
}

/** Renders a dialog itself, or takes one from the two shared files that export one. Either quote, any import form. */
function rendersDialog(code: string): boolean {
  if (/@radix-ui\/react-(?:alert-)?dialog|role=\{?["'](?:alert)?dialog["']|<dialog\b/.test(code)) return true;
  return [...code.matchAll(/^import\s+([^;]*?)\s+from\s+["']([^"']+)["']/gm)].some(([, names, from]) =>
    /\/Sheet$/.test(from!) ? !names!.startsWith("type ") && /^\w|\bdefault\b|\*/.test(names!)
      : /\/StepUp$/.test(from!) && /\bConfirm\b|\*/.test(names!));
}

const dialogFiles = readdirSync(src, { recursive: true, encoding: "utf8" })
  .filter((name) => name.endsWith(".tsx") && !name.endsWith(".test.tsx") && !name.startsWith("routes/_dev/"))
  .filter((name) => rendersDialog(readFileSync(src + name, "utf8")));

describe("UI review coverage", () => {
  it("has a row for every route", () => {
    expect(rowless(ALL_ROUTES, report)).toEqual([]);
  });

  it("notices a route with no row", () => {
    expect(rowless(["/projects", "/nowhere"], report)).toEqual(["/nowhere"]);
    expect(rowless(["/projects"], report.replace("\n| `/projects` |", "\n| removed |"))).toEqual(["/projects"]);
  });

  it("measured every state of every screen in both themes at four widths", () => {
    expect(unmeasured(ALL_ROUTES, matrix)).toEqual([]);
  });

  it("notices a missing screen, state, theme, width or reason", () => {
    const plant = (change: (states: Record<string, Cells | string>, whole: Matrix) => void) => {
      const copy = structuredClone(matrix);
      change(copy.routes["/projects"]!, copy);
      return unmeasured(["/projects"], copy);
    };
    expect(plant(() => undefined)).toEqual([]);
    expect(plant((_, whole) => { delete whole.routes["/projects"]; })).toHaveLength(48);
    expect(plant((states) => { delete states["read-only"]; })).toHaveLength(8);
    expect(plant((states) => { delete (states.normal as Cells).dark; })).toEqual(WIDTHS.map((width) => `/projects normal dark ${width}`));
    expect(plant((states) => { (states.error as Cells).light!.pop(); })).toEqual(["/projects error light 1440"]);
    expect(plant((states) => { states.partial = " "; })).toHaveLength(8);
    expect(plant((states) => { states["dialog: x"] = "not looked at"; })).toHaveLength(8);
    expect(plant((_, whole) => { whole.widths = [375, 1440]; })).toEqual(["widths 375,1440"]);
  });

  it("found no page overflow and no axe violation in any cell", () => {
    expect(faults(matrix)).toEqual([]);
  });

  it("lists exactly the screens with a small target in the report", () => {
    const small = Object.entries(matrix.routes).filter(([, states]) => Object.values(states).some((cells) => typeof cells !== "string" && Object.values(cells).flat().includes("small"))).map(([route]) => route);
    const listed = [...report.split("The screens: ").at(-1)!.matchAll(/`([^`]+)`/g)].map((m) => m[1]!);
    expect(listed.sort()).toEqual(small.sort());
  });

  it("notices an axe violation, an overflow or an unknown fault, named in the report or not", () => {
    for (const fault of ["page-has-heading-one", "color-contrast small", "overflow", "looked fine"]) {
      const copy = structuredClone(matrix);
      (copy.routes["/verify"]!.loading as Cells).dark![2] = fault;
      expect(faults(copy)).toEqual([`/verify loading dark 1024: ${fault}`]);
    }
  });

  it("has every path __root.tsx compares in ALL_ROUTES", () => {
    expect(strays(root)).toEqual([]);
  });

  it("notices a path compared outside ALL_ROUTES", () => {
    expect(strays('if (route.path === "/secret") return; const X = /^\\/hidden\\/([0-9]+)$/;'))
      .toEqual(["/secret", "/^\\/hidden\\/([0-9]+)$/"]);
  });

  it("sees a shared dialog however it is imported", () => {
    for (const code of [
      "import { Confirm, needsStepUp } from '../../components/ui/StepUp';",
      'import {\n  Confirm as Ask,\n  StepUp,\n} from "../ui/StepUp";',
      "import * as Step from '../ui/StepUp'",
      "import Sheet from './Sheet';",
      'import Sheet, { Pill } from "../history/Sheet";',
      "<div role={'dialog'}>",
    ]) expect(rendersDialog(code), code).toBe(true);
    expect(rendersDialog('import { StepUp } from "../ui/StepUp"; import { Pill } from "./Sheet";')).toBe(false);
  });

  it("names every file that renders a dialog or sheet", () => {
    expect(dialogFiles.length).toBeGreaterThan(30);
    expect(dialogFiles.filter((name) => !report.includes(`\`${name}\``))).toEqual([]);
  });
});

import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

/** SUP-001 / P4: a file that renders `role="alert"` must show a correlation reference. */
const SRC = join(__dirname, "..");
const REFERENCE = /\b(?:ErrorReference|ErrorSummary|PanelError)\b/;

/** File -> why its alerts never show an API failure. */
const ALLOWED: Record<string, string> = {
  "components/requisitions/SubmitSummary.tsx": "client-side validation summary of the draft before submit",
  "components/requisitions/changes/ChangeCards.tsx": "client-side summary of fields the amendment must still fill",
  "components/sourcing/editor/ItemsCard.tsx": "client-side note about quantities",
};

function sources(dir: string): Record<string, string> {
  const found: Record<string, string> = {};
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) Object.assign(found, sources(path));
    else if (path.endsWith(".tsx") && !path.endsWith(".test.tsx")) found[relative(SRC, path)] = readFileSync(path, "utf8");
  }
  return found;
}

/** Files that render an alert without any reference component. `_dev` galleries are exempt. */
export function unreferenced(files: Record<string, string>, allowed: Record<string, string>): string[] {
  return Object.entries(files)
    .filter(([name, text]) => !name.startsWith("routes/_dev/") && /role=["']alert["']/.test(text) && !REFERENCE.test(text) && !(name in allowed))
    .map(([name]) => name);
}

describe("SUP-001 error reference guard", () => {
  it("every alert-rendering file shows a reference or is allow-listed", () => {
    expect(unreferenced(sources(SRC), ALLOWED)).toEqual([]);
  });

  it("fails on a component that calls the API and renders an alert without a reference", () => {
    const planted = { "components/planted.tsx": 'apiClient.GET("/x"); return <p role="alert">{error}</p>;' };
    expect(unreferenced(planted, ALLOWED)).toEqual(["components/planted.tsx"]);
    expect(unreferenced({ "components/ok.tsx": '<p role="alert"><ErrorReference /></p>' }, ALLOWED)).toEqual([]);
  });

  it("allow-list entries still render an alert and import no reference", () => {
    const files = sources(SRC);
    for (const name of Object.keys(ALLOWED)) {
      expect(files[name], name).toMatch(/role=["']alert["']/);
      expect(files[name], name).not.toMatch(REFERENCE);
    }
  });
});

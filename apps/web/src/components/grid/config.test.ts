import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// The compile-time gate itself is `tsc`; this pins the declaration so loosening it is a test failure too.
describe("GridColumnDef", () => {
  it("requires meta (and so help) on every grid column", () => {
    const source = readFileSync(new URL("./config.ts", import.meta.url), "utf8");
    expect(source).toMatch(/export type GridColumnDef<TData extends RowData> = ColumnDef<GridFeatures, TData, unknown> & WithMeta;/);
    expect(source).toMatch(/type WithMeta = \{ meta: GridColumnMeta \};/);
    expect(source).toMatch(/help: HelpTermId \| null;/);
  });
});

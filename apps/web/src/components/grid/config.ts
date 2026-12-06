import {
  columnOrderingFeature,
  columnPinningFeature,
  columnResizingFeature,
  columnSizingFeature,
  columnVisibilityFeature,
  rowPaginationFeature,
  rowSelectionFeature,
  rowSortingFeature,
  tableFeatures,
  createColumnHelper,
  type AccessorFn,
  type ColumnDef,
  type DeepKeys,
  type DeepValue,
  type DisplayColumnDef,
  type IdentifiedColumnDef,
  type RowData,
} from "@tanstack/react-table";
import type { ReactTable } from "@tanstack/react-table";

import type { HelpTermId } from "../../help/terms";

export type GridColumnMeta = {
  label: string;
  numeric?: boolean;
  /** Glossary term for the header help bubble; `null` only when the label needs no explanation. */
  help: HelpTermId | null;
};

export const GRID_FEATURES = tableFeatures({
  columnMeta: {} as GridColumnMeta,
  columnOrderingFeature,
  columnPinningFeature,
  columnResizingFeature,
  columnSizingFeature,
  columnVisibilityFeature,
  rowPaginationFeature,
  rowSelectionFeature,
  rowSortingFeature,
});

export type GridFeatures = typeof GRID_FEATURES;
type WithMeta = { meta: GridColumnMeta };

/** `meta` is required: a column with no `meta` (so no `help` decision) fails `tsc`, here and in DataGrid. */
export type GridColumnDef<TData extends RowData> = ColumnDef<GridFeatures, TData, unknown> & WithMeta;

/**
 * The only way grid columns are authored. Every column it returns carries `meta`, so `columns()` yields
 * `GridColumnDef[]` and DataGrid never sees an optional-meta column.
 */
export function gridColumnHelper<TData extends RowData>() {
  const helper = createColumnHelper<GridFeatures, TData>();
  return {
    // typed input: a bare object with no `meta` is a type error here, not a runtime crash in Header
    columns: (columns: readonly GridColumnDef<TData>[]) => columns as GridColumnDef<TData>[],
    display: (column: DisplayColumnDef<GridFeatures, TData> & WithMeta) => helper.display(column) as unknown as GridColumnDef<TData>,
    accessor: <
      TAccessor extends AccessorFn<TData> | DeepKeys<TData>,
      TValue extends TAccessor extends AccessorFn<TData, infer TReturn> ? TReturn : TAccessor extends DeepKeys<TData> ? DeepValue<TData, TAccessor> : never,
    >(
      accessor: TAccessor,
      column: (TAccessor extends AccessorFn<TData> ? DisplayColumnDef<GridFeatures, TData, TValue> : IdentifiedColumnDef<GridFeatures, TData, TValue>) & WithMeta,
    ) => helper.accessor(accessor, column) as unknown as GridColumnDef<TData>,
  };
}
export type GridTable<TData extends RowData> = ReactTable<GridFeatures, TData>;

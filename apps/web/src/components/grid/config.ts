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
export type GridColumnDef<TData extends RowData> = ColumnDef<GridFeatures, TData, unknown>;

type WithMeta = { meta: GridColumnMeta };

/** The only way grid columns are authored: `meta` (and so `help`) is required, so omitting either fails `tsc`. */
export function gridColumnHelper<TData extends RowData>() {
  const helper = createColumnHelper<GridFeatures, TData>();
  return {
    columns: helper.columns,
    display: (column: DisplayColumnDef<GridFeatures, TData> & WithMeta) => helper.display(column),
    accessor: <
      TAccessor extends AccessorFn<TData> | DeepKeys<TData>,
      TValue extends TAccessor extends AccessorFn<TData, infer TReturn> ? TReturn : TAccessor extends DeepKeys<TData> ? DeepValue<TData, TAccessor> : never,
    >(
      accessor: TAccessor,
      column: (TAccessor extends AccessorFn<TData> ? DisplayColumnDef<GridFeatures, TData, TValue> : IdentifiedColumnDef<GridFeatures, TData, TValue>) & WithMeta,
    ) => helper.accessor(accessor, column),
  };
}
export type GridTable<TData extends RowData> = ReactTable<GridFeatures, TData>;

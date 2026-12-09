import { apiClient } from "../../api/client";
import { putServerGridPreferences, type GridViewDefinition } from "../../lib/grid-preferences";
import { MAX_NO_VALUE, MAX_TAGS } from "./filters";
import { GRAINS, PERIODS, isId, writeView, type ChartPeriod, type Grain, type Target } from "./model";

export const REPORT_VIEWS_GRID = "reporting.views";

/** A pointer to a report, never its data: no href, name of a record or figure is stored. */
export type ReportView = { id: string; name: string; target: Target; grain: Grain; period: ChartPeriod; from?: string; to?: string; tags?: string[]; noValue?: string[] };

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value);
const isText = (value: unknown) => typeof value === "string" && value !== "";
const isKey = (table: object, value: unknown) => typeof value === "string" && Object.hasOwn(table, value);

export function isTarget(value: unknown): value is Target {
  if (!isRecord(value)) return false;
  if (value.kind === "organization" || value.kind === "mine") return !("id" in value);
  // Same character class as the reporting route patterns in routes/__root.tsx.
  return (value.kind === "unit" || value.kind === "project") && isId(value.id);
}

export function isReportView(value: unknown): value is ReportView {
  if (!isRecord(value)) return false;
  const isDate = (date: unknown) => date === undefined || (value.period === "range" && typeof date === "string" && /^\d{4}-\d{2}-\d{2}$/.test(date));
  if (!isTarget(value.target)) return false;
  const filtersAllowed = value.target.kind !== "project";
  const isFilter = (list: unknown, max: number) => list === undefined || (filtersAllowed && Array.isArray(list) && list.length <= max && list.every(isId));
  return isText(value.id) && isText(value.name) && isKey(GRAINS, value.grain) && isKey(PERIODS, value.period) && isDate(value.from) && isDate(value.to)
    && isFilter(value.tags, MAX_TAGS) && isFilter(value.noValue, MAX_NO_VALUE);
}

export const pathFor = (target: Target) => ("id" in target ? `/reporting/${target.kind}s/${target.id}` : target.kind === "mine" ? "/reporting/mine" : "/reporting");

export const reportViewHref = ({ target, grain, period, from, to, tags, noValue }: ReportView): string => pathFor(target) + writeView({ grain, period, from, to, tags, noValue });

/** Null = could not load, so the caller must not write over what it never received. */
export async function loadReportViews(): Promise<ReportView[] | null> {
  // ponytail: one GET per reporting page mount; share a query if PERF-003 is missed at reference volume.
  try {
    const { data } = await apiClient.GET("/api/v1/me/grid-preferences/{grid_id}", { params: { path: { grid_id: REPORT_VIEWS_GRID } } });
    if (!data) return null;
    return (data.preferences.views as unknown[]).filter(isReportView);
  } catch {
    return null;
  }
}

// ponytail: last write wins across tabs (E17-S06); add If-Match to the preference PUT if a view is reported lost.
// `density` is required by the document shape and ignored for reports.
export const saveReportViews = (views: ReportView[]): Promise<boolean> =>
  putServerGridPreferences(REPORT_VIEWS_GRID, { density: "comfortable", views: views as unknown as GridViewDefinition[] });

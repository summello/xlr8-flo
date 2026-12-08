import type { components, operations } from "../../api/generated/schema";
import { formatDate, formatDateTime, formatMonth } from "../../lib/format";
import type { FormatPreferences } from "../../lib/preferences";

export type Target = { kind: "organization" } | { kind: "mine" } | { kind: "unit"; id: string } | { kind: "project"; id: string };
/** D-35: the label for the figures covering only what the reader can read. */
export const MINE_LABEL = "Your projects";
/** "mine" reads the organisation row of a definition's `time_basis`. */
export const basisKind = (kind: Target["kind"]) => (kind === "mine" ? "organization" : kind);
type TimeSeries = components["schemas"]["TimeSeriesRead"];
export type TimeBucket = components["schemas"]["TimeBucket"];
export type Grain = Exclude<TimeSeries["grain"], "range">;
export type ChartPeriod = Exclude<TimeSeries["period"], "life">;

export const GRAINS: Record<Grain, string> = { year: "Year", quarter: "Quarter", fiscal_period: "Fiscal period", month: "Month", week: "Week" };
export const PERIODS: Record<ChartPeriod, string> = { mtd: "Month to date", qtd: "Quarter to date", ytd: "Year to date", fiscal_year: "Fiscal year", range: "Date range" };
/** Fixed order: series N is `--chart-N` (MASTER 2.6). */
export const BUCKETS = ["allocated", "reserved", "committed", "actual", "available"] as const;
export type Bucket = (typeof BUCKETS)[number];
export const series = (bucket: Bucket) => BUCKETS.indexOf(bucket) + 1;

export const targetQuery = (kind: Target["kind"], id: string | undefined) =>
  kind === "unit" ? { unit_id: id } : kind === "project" ? { project_id: id } : {};

export function bucketLabel(grain: TimeSeries["grain"], bucket: TimeBucket): string {
  if (grain === "year") return `FY${bucket.fiscal_year}`;
  if (grain === "quarter") return `FY${bucket.fiscal_year} Q${bucket.number}`;
  if (grain === "fiscal_period") return `FY${bucket.fiscal_year} P${bucket.number}`;
  if (grain === "month") return formatMonth(bucket.starts_on!);
  if (grain === "week") return `Week ${bucket.number}`;
  return "Whole period";
}

export const bucketDates = (bucket: TimeBucket): string =>
  bucket.starts_on ? `${formatDate(bucket.starts_on)} – ${formatDate(bucket.ends_on)}` : `Up to ${formatDate(bucket.ends_on)}`;

export function freshness(summary: components["schemas"]["SummaryStatus"]): { tone: "current" | "stale" | "failed" | "never"; text: string } {
  if (summary.status === "never") return { tone: "never", text: "Figures appear after the first summary refresh." };
  const asOf = `As of ${formatDateTime(summary.as_of)}.`;
  if (summary.last_attempt === "failed") return { tone: "failed", text: `${asOf} The last refresh failed, so these figures are from that time.` };
  if (summary.status === "stale") return { tone: "stale", text: `${asOf} Newer entries exist; an update is coming.` };
  return { tone: "current", text: asOf };
}

/** `tags`, `noValue` and `by` are label ids (TAG-007, TAG-016); an empty list is omitted, never `[]`. */
export type View = { grain: Grain; period: ChartPeriod; from?: string; to?: string; cursor?: string; tags?: string[]; noValue?: string[]; by?: string };

export const isId = (value: unknown): value is string => typeof value === "string" && /^[0-9a-f-]{36}$/.test(value);
const ids = (values: string[]) => [...new Set(values.filter(isId))].sort();

export function readView(search: string): View {
  const query = new URLSearchParams(search);
  const grain = query.get("grain") ?? "";
  const period = query.get("period") ?? "";
  const view: View = {
    grain: Object.hasOwn(GRAINS, grain) ? (grain as Grain) : "month",
    period: Object.hasOwn(PERIODS, period) ? (period as ChartPeriod) : "fiscal_year",
  };
  if (view.period === "range") {
    const from = query.get("from"), to = query.get("to");
    if (from) view.from = from;
    if (to) view.to = to;
  }
  const tags = ids(query.getAll("tag")), noValue = ids(query.getAll("no_value")), by = query.get("by");
  if (tags.length) view.tags = tags;
  if (noValue.length) view.noValue = noValue;
  if (isId(by)) view.by = by;
  const cursor = query.get("cursor");
  if (cursor) view.cursor = cursor;
  return view;
}

export function writeView(view: View): string {
  const query = new URLSearchParams({ grain: view.grain, period: view.period });
  if (view.period === "range") {
    if (view.from) query.set("from", view.from);
    if (view.to) query.set("to", view.to);
  }
  for (const id of view.tags ?? []) query.append("tag", id);
  for (const id of view.noValue ?? []) query.append("no_value", id);
  if (view.by) query.set("by", view.by);
  if (view.cursor) query.set("cursor", view.cursor);
  return `?${query}`;
}

type ExportParams = operations["export_report_api_v1_reporting_export_get"]["parameters"]["query"];
export type ExportFormat = ExportParams["format"];
const GROUP_MARKS: readonly string[] = [",", ".", " ", "\u00a0", "\u202f", "'", "\u2019", ""] satisfies NonNullable<ExportParams["group_mark"]>[];

/** The page's filters and the marks and zone the reader already sees; never the table cursor. */
export function exportQuery(target: Exclude<Target, { kind: "mine" }>, view: View, format: ExportFormat, prefs: FormatPreferences): ExportParams {
  const parts = new Intl.NumberFormat(prefs.locale ?? undefined).formatToParts(1234567.5);
  const mark = (type: "decimal" | "group") => parts.find((part) => part.type === type)?.value ?? "";
  const decimal = mark("decimal") === "," ? "," : ".";
  const found = GROUP_MARKS.includes(mark("group")) ? mark("group") : ",";
  return {
    format,
    ...targetQuery(target.kind, target.kind === "organization" ? undefined : target.id),
    grain: view.grain,
    period: view.period,
    ...(view.period === "range" ? { from: view.from, to: view.to } : {}),
    ...(target.kind !== "project" && view.tags?.length ? { tag: view.tags } : {}),
    ...(target.kind !== "project" && view.noValue?.length ? { no_value: view.noValue } : {}),
    time_zone: prefs.timeZone ?? Intl.DateTimeFormat().resolvedOptions().timeZone,
    decimal_mark: decimal,
    group_mark: (found === decimal ? "" : found) as ExportParams["group_mark"],
  };
}

/** Saves a blob response under the name the server gave it, and returns that name. */
export function saveDownload(blob: Blob, response: Response, fallback: string): string {
  const filename = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") ?? "")?.[1] ?? fallback;
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
  return filename;
}

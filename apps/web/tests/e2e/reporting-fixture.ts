import type { Page } from "@playwright/test";
import type { components } from "../../src/api/generated/schema";
import { stubProjects } from "./projects-fixture";

type Schemas = components["schemas"];
export const buId = "66666666-6666-4666-8666-666666666666";
export const ouId = "77777777-7777-4777-8777-777777777777";
export const reportProjectId = "88888888-8888-4888-8888-888888888888";
export const subProjectId = "99999999-9999-4999-8999-999999999999";

const names = { "budget.actual": "Actual", "budget.allocated": "Allocated", "budget.available": "Available", "budget.committed": "Committed", "budget.reserved": "Reserved", "budget.utilization": "Utilization" } as const;
/** Served order is by code, as the registry route sorts. */
export const definitions: Schemas["KpiDefinitionRead"][] = Object.entries(names).map(([code, name]) => ({
  code, name, version: 1, definition: `${name} in scope.`, source: "project_balance via budget.service", calculation: `SUM(${name.toLowerCase()})`,
  time_basis: { organization: ["life"], unit: ["life"], project: ["mtd", "life"] }, currency_basis: "Organization base currency.", refresh: "live", audiences: ["executive", "operational"], unit: code === "budget.utilization" ? "percent" : "money",
}));
export const kpiValues: Record<string, string> = { "budget.allocated": "1000.0000", "budget.reserved": "100.0000", "budget.committed": "200.0000", "budget.actual": "300.0000", "budget.available": "400.0000", "budget.utilization": "0.60" };
export const rate = { from_currency: "EUR", rate: "1.0850", effective_date: "2026-12-04", source: "ECB" };

const amounts = (allocated: string, reserved: string, committed: string, actual: string, available: string) => ({ allocated, reserved, committed, actual, available });
const day = (offset: number) => new Date(Date.UTC(2026, 3, 1) + offset * 86_400_000).toISOString().slice(0, 10);
export const months: Schemas["TimeBucket"][] = Array.from({ length: 12 }, (_, i) => ({
  starts_on: new Date(Date.UTC(2026, 3 + i, 1)).toISOString().slice(0, 10), ends_on: new Date(Date.UTC(2026, 4 + i, 0)).toISOString().slice(0, 10), fiscal_year: 2027, number: ((3 + i) % 12) + 1,
  ...(i === 1 ? amounts("0.0000", "0.0000", "0.0000", "0.0000", "0.0000") : amounts("100.0000", i === 2 ? "-25.0000" : "5.0000", `${20 + i}.0000`, "10.0000", "65.0000")),
}));
const quarters: Schemas["TimeBucket"][] = [0, 1, 2, 3].map(i => ({ starts_on: months[i * 3]!.starts_on, ends_on: months[i * 3 + 2]!.ends_on, fiscal_year: 2027, number: i + 1, ...amounts("300.0000", "10.0000", "60.0000", "30.0000", "200.0000") }));
const weekly: Schemas["TimeBucket"][] = Array.from({ length: 1045 }, (_, i) => ({ starts_on: day(i * 7), ends_on: day(i * 7 + 6), fiscal_year: null, number: (i % 52) + 1, ...amounts("1.0000", "0.0000", "0.0000", "1.0000", "0.0000") }));
/** Actual is 0.01 away from the sum of the monthly actuals (11 × 10.00): D-52, never add buckets up. */
export const whole: Schemas["TimeBucket"] = { starts_on: "2026-04-01", ends_on: "2027-03-31", fiscal_year: null, number: null, ...amounts("1100.0000", "30.0000", "300.0000", "110.0100", "660.0000") };

const total = { currency: "USD", ...amounts("1000.0000", "100.0000", "200.0000", "300.0000", "400.0000") };
const bu: Schemas["DrillUnit"] = { id: buId, parent_id: null, code: "INFRA", name: "Infrastructure", kind: "bu", active: true, totals: [total, { ...total, currency: "EUR" }] };
const ou: Schemas["DrillUnit"] = { id: ouId, parent_id: buId, code: "OPS", name: "Field Operations", kind: "ou", active: false, totals: [] };
const projectRow: Schemas["DrillProject"] = { id: reportProjectId, number: "PRJ-0007", name: "Plant renewal", status: "active", totals: [total] };
const subRow: Schemas["DrillProject"] = { id: subProjectId, number: "PRJ-0008", name: "Cooling", status: "active", totals: [total] };

export type SharedWrite = { method: string; path: string; body: Record<string, unknown> | null; key: string | undefined; ifMatch: string | undefined; csrf: string | undefined };
export type Options = { denyCode?: string; denyDefinitions?: boolean; status?: "current" | "stale" | "failed" | "never"; unitError?: 403 | 404; baseUnset?: boolean; delayMs?: number; weeks?: boolean; views?: unknown[]; viewsError?: boolean; putError?: boolean; exportError?: boolean; exportDelayMs?: number; shared?: unknown[]; canPublish?: boolean; sharedError?: boolean; sharedWriteStatus?: number; home?: unknown[]; homePutError?: boolean; denyValues?: boolean; tooLarge?: boolean; queueError?: boolean; exports?: Schemas["ReportExportRead"][]; exportsError?: boolean; dimensions?: Schemas["ReportDimensionRead"][]; dimensionsDelayMs?: number; notReportable?: boolean };
export const notReportableDetail = "Filter on a reporting dimension you can see.";
const labelId = (n: number) => `bbbbbbbb-0000-4000-8000-0000000000${String(n).padStart(2, "0")}`;
export const fundingId = labelId(1), riskId = labelId(2), grantId = labelId(11), loanId = labelId(12), oldId = labelId(13), highId = labelId(21), lowId = labelId(22), unknownId = labelId(99);
const dimensionTag = (id: string, name: string, retired = false) => ({ id, name, retired, swatch: "teal" as const });
export const dimensions: Schemas["ReportDimensionRead"][] = [
  { id: fundingId, name: "Funding Source", selection: "multi", tags: [dimensionTag(grantId, "Grant"), dimensionTag(loanId, "Loan"), dimensionTag(oldId, "Old", true)] },
  { id: riskId, name: "Risk Tier", selection: "single", tags: [dimensionTag(highId, "High"), dimensionTag(lowId, "Low")] },
];
export const tooManyDetail = "You already have 3 exports running. Wait for one to finish or cancel one.";
const exportId = (n: number) => `aaaaaaaa-0000-4000-8000-00000000000${n}`;
export const exportRow = (n: number, status: Schemas["ReportExportRead"]["status"], extra: Partial<Schemas["ReportExportRead"]> = {}): Schemas["ReportExportRead"] => ({
  id: exportId(n), format: "xlsx", target: { kind: "organization", id: null }, request: { grain: "month", period: "fiscal_year", from: null, to: null }, status, progress: null,
  file_name: status === "done" ? "xlr8flo-organization-report-2026-12-07.xlsx" : null, size_bytes: null, rows: null, error: null, created_at: "2026-12-07T06:00:00Z", finished_at: null, expires_at: null, ...extra,
});
export const exportDetail = "Set the organisation base currency first.";
export type Logged = { path: string; query: URLSearchParams; start: number; end: number };
export const at = "2026-12-07T06:00:00Z";

export async function stubReporting(page: Page, options: Options = {}) {
  await stubProjects(page);
  const state = { ...options, views: options.views ?? [], requests: [] as Logged[], puts: [] as { views: unknown[]; csrf: string | undefined }[], writes: [] as string[], shared: (options.shared ?? []) as Record<string, unknown>[], sharedWrites: [] as SharedWrite[], sharedReads: 0, homePuts: [] as unknown[][], posts: [] as { path: string; body: unknown; key: string | undefined }[] };
  page.on("request", request => {
    const { pathname } = new URL(request.url());
    if (request.method() !== "GET" && pathname.startsWith("/api/v1/")) state.writes.push(`${request.method()} ${pathname}`);
  });
  await page.route("**/api/v1/me/grid-preferences/reporting.views", async route => {
    const put = route.request().method() === "PUT";
    if (put) state.puts.push({ views: (route.request().postDataJSON() as { views: unknown[] }).views, csrf: route.request().headers()["x-csrf-token"] });
    if (state.delayMs) await new Promise(resolve => setTimeout(resolve, state.delayMs));
    if (put ? state.putError : state.viewsError) return route.fulfill({ status: 503, json: { status: 503 } });
    if (put) state.views = state.puts.at(-1)!.views;
    return route.fulfill({ json: { grid_id: "reporting.views", preferences: { density: "comfortable", views: state.views }, stored: state.views.length > 0 } });
  });
  await page.route("**/api/v1/me/grid-preferences/dashboard.home", async route => {
    if (route.request().method() === "PUT") {
      const body = (route.request().postDataJSON() as { views: unknown[] }).views;
      state.homePuts.push(body);
      if (state.homePutError) return route.fulfill({ status: 500, json: { status: 500 } });
      state.home = body;
    }
    return route.fulfill({ json: { grid_id: "dashboard.home", preferences: { density: "comfortable", views: state.home ?? [] }, stored: state.home !== undefined } });
  });
  await page.route("**/api/v1/reporting/**", async route => {
    const url = new URL(route.request().url()); const path = url.pathname; const query = url.searchParams;
    const logged: Logged = { path, query, start: Date.now(), end: 0 };
    state.requests.push(logged);
    if (state.delayMs) await new Promise(resolve => setTimeout(resolve, state.delayMs));
    logged.end = Date.now();
    const send = (data: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(data) });
    const problem = (status: number, detail: string, field?: string) => send({ status, detail, title: "Request failed", type: "about:blank", correlation_id: "fixture", errors: field ? [{ field, message: detail }] : null }, status);
    const projectScope = query.has("project_id") || path.includes("/drill/projects/");
    const unitScope = query.has("unit_id") || path.includes("/drill/units/");
    const scope = () => (projectScope ? "project" : unitScope ? "unit" : "organization");
    if (path.startsWith("/api/v1/reporting/exports")) {
      if (route.request().method() === "POST") {
        state.posts.push({ path, body: route.request().postDataJSON(), key: route.request().headers()["idempotency-key"] });
        if (state.exportDelayMs) await new Promise(resolve => setTimeout(resolve, state.exportDelayMs));
        if (state.queueError) return problem(409, tooManyDetail);
        const id = /exports\/([^/]+)\/cancel$/.exec(path)?.[1];
        const held = state.exports?.find(row => row.id === id);
        if (!id) return send(exportRow(0, "queued"), 202);
        return send({ ...held!, status: held!.status === "queued" ? "cancelled" : "running" }, 202);
      }
      if (path.endsWith("/file")) return route.fulfill({ status: 200, contentType: "application/octet-stream", headers: { "Content-Disposition": 'attachment; filename="stored.xlsx"' }, body: "report" });
      return state.exportsError ? problem(503, "The service is unavailable.") : send(state.exports ?? []);
    }
    if (path === "/api/v1/reporting/export") {
      if (state.exportDelayMs) await new Promise(resolve => setTimeout(resolve, state.exportDelayMs));
      if (state.exportError) return problem(409, exportDetail);
      if (state.tooLarge) return send({ status: 422, detail: "This report has more than 5,000 rows.", title: "Request failed", type: "about:blank", correlation_id: "fixture", checks: { problem: "export_too_large" } }, 422);
      const filename = `xlr8flo-${scope()}-report-2026-12-07.${query.get("format")}`;
      return route.fulfill({ status: 200, contentType: "application/octet-stream", headers: { "Content-Disposition": `attachment; filename="${filename}"` }, body: "report" });
    }
    if (state.notReportable && query.has("tag")) return send({ status: 422, detail: notReportableDetail, title: "Request failed", type: "about:blank", correlation_id: "fixture", checks: { problem: "not_reportable" } }, 422);
    if (path === "/api/v1/reporting/dimensions") {
      if (state.dimensionsDelayMs) await new Promise(resolve => setTimeout(resolve, state.dimensionsDelayMs));
      return send(state.dimensions ?? []);
    }
    if (path === "/api/v1/reporting/breakdown" || path === "/api/v1/reporting/breakdown/mine") {
      const group = (state.dimensions ?? []).find(item => item.id === query.get("group_id"))!;
      const rows = [...group.tags.map(({ id, name, retired, swatch }) => ({ tag_id: id, name, retired, swatch, trees: 1, totals: [total] })), { tag_id: null, name: "(No value)", retired: false, swatch: null, trees: 2, totals: [] }];
      return send({ group, scope: { kind: scope(), id: query.get("unit_id") }, overlapping: group.selection === "multi", rows, refreshed_at: at, refresh: "live" });
    }
    if (state.unitError && unitScope) return problem(state.unitError, "Unit report refused.");
    const fx = projectScope ? [] : [rate];
    const target = { kind: scope(), id: query.get("project_id") ?? query.get("unit_id") };
    if (path === "/api/v1/reporting/kpis/") return state.denyDefinitions ? problem(403, "You do not have permission.") : send(definitions);
    const code = /\/kpis\/([^/]+)\/(?:values|mine)$/.exec(path)?.[1];
    if (code) {
      if (code === state.denyCode || (state.denyValues && path.endsWith("/values"))) return problem(403, "You do not have permission.");
      if (state.baseUnset) return problem(409, "Set the organisation base currency first.");
      return send({ code, version: 1, scope: target, period: "life", range: null, as_of: "2026-12-07", currency: "USD", value: kpiValues[code], fx, refresh: "live", refreshed_at: at });
    }
    if (path === "/api/v1/reporting/time-series" || path === "/api/v1/reporting/time-series/mine") {
      if (state.baseUnset) return problem(409, "Set the organisation base currency first.");
      const grain = query.get("grain") as Schemas["TimeSeriesRead"]["grain"];
      const from = query.get("from"), to = query.get("to");
      if (query.get("period") === "range" && (!from || !to || to < from)) return problem(422, "Supply from and to with to on or after from.", "range");
      const status = state.status ?? "current";
      const buckets = status === "never" ? [] : grain === "range" ? [whole] : state.weeks ? weekly : grain === "quarter" ? quarters : months;
      const when = status === "never" ? null : at;
      return send({ scope: target, grain, period: query.get("period"), range: { from: "2026-04-01", to: "2027-03-31" }, as_of: "2026-12-07", currency: "USD", buckets, fx,
        summary: { summary: "ledger_day", status: status === "failed" ? "current" : status, as_of: when, refreshed_at: when, last_attempt_at: when, last_attempt: status === "never" ? null : status === "failed" ? "failed" : "ok" } });
    }
    const cursor = query.get("cursor");
    if (cursor === "gone") return problem(422, "Invalid cursor. Restart paging.", "cursor");
    const paging = { next_cursor: cursor ? null : "page-2", refresh: "live", refreshed_at: at };
    if (path === "/api/v1/reporting/drill") return send({ totals: [total], rows: [bu, ou], ...paging });
    if (path === `/api/v1/reporting/drill/units/${buId}`) return send({ unit: bu, units: [ou], rows: [projectRow], ...paging });
    if (path === `/api/v1/reporting/drill/projects/${reportProjectId}`) return send({ project: projectRow, own: [total], rows: [subRow], ...paging });
    return problem(404, "Not found.");
  });
  // Registered after the reporting catch-all: Playwright runs matching routes newest first.
  await page.route("**/api/v1/reporting/shared-views**", async route => {
    const request = route.request(), method = request.method(), path = new URL(request.url()).pathname;
    if (method === "GET") state.sharedReads += 1;
    else state.sharedWrites.push({ method, path, body: request.postDataJSON() as Record<string, unknown> | null, key: request.headers()["idempotency-key"], ifMatch: request.headers()["if-match"], csrf: request.headers()["x-csrf-token"] });
    if (state.delayMs) await new Promise(resolve => setTimeout(resolve, state.delayMs));
    if (method === "GET") return state.sharedError ? route.fulfill({ status: 503, json: { status: 503 } }) : route.fulfill({ json: { views: state.shared.filter(view => view.status === "published"), can_publish: state.canPublish ?? false } });
    if (state.sharedWriteStatus) {
      const status = state.sharedWriteStatus; state.sharedWriteStatus = undefined;
      return route.fulfill({ status, json: { status, detail: "Server says no." } });
    }
    if (path === "/api/v1/reporting/shared-views") {
      const view = { ...state.sharedWrites.at(-1)!.body, id: `shared-${state.sharedWrites.length}`, version: 1, status: "published" };
      state.shared.push(view);
      return route.fulfill({ status: 201, json: view });
    }
    const id = path.split("/")[5];
    const index = state.shared.findIndex(view => view.id === id);
    const current = state.shared[index]!;
    const next = { ...current, ...(method === "PUT" ? state.sharedWrites.at(-1)!.body : { status: "retired" }), version: (current.version as number) + 1 };
    state.shared[index] = next;
    return route.fulfill({ json: next });
  });
  return state;
}

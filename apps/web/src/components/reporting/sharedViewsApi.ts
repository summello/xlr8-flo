import { apiClient } from "../../api/client";
import type { components } from "../../api/generated/schema";
import { writeHeaders } from "../../features/auth/api";
import type { Target, View } from "./model";
import { isReportView, type ReportView } from "./views";

export type SharedView = components["schemas"]["SharedViewRead"];
export type SharedViewBody = components["schemas"]["SharedViewWrite"];

/** Null = drop it: a served view is navigable only if it is a valid pointer to a report. */
export function toReportView(view: SharedView): ReportView | null {
  const { id, name, unit_id, project_id, grain, period, from_date, to_date, tag_ids, no_value_ids } = view;
  if (unit_id !== null && project_id !== null) return null;
  const target: Target = unit_id !== null ? { kind: "unit", id: unit_id } : project_id !== null ? { kind: "project", id: project_id } : { kind: "organization" };
  const candidate: unknown = { id, name, target, grain, period, ...(from_date !== null ? { from: from_date } : {}), ...(to_date !== null ? { to: to_date } : {}), ...(tag_ids?.length ? { tags: tag_ids } : {}), ...(no_value_ids?.length ? { noValue: no_value_ids } : {}) };
  return isReportView(candidate) ? candidate : null;
}

export function bodyFor(name: string, target: Target, view: View): SharedViewBody {
  const range = view.period === "range";
  return {
    name,
    unit_id: target.kind === "unit" ? target.id : null,
    project_id: target.kind === "project" ? target.id : null,
    grain: view.grain,
    period: view.period,
    from_date: range ? (view.from ?? null) : null,
    to_date: range ? (view.to ?? null) : null,
    tag_ids: target.kind === "project" ? [] : (view.tags ?? []),
    no_value_ids: target.kind === "project" ? [] : (view.noValue ?? []),
  };
}

/** Null = could not load. */
export async function loadSharedViews(): Promise<{ views: SharedView[]; canPublish: boolean } | null> {
  try {
    const { data } = await apiClient.GET("/api/v1/reporting/shared-views");
    return data ? { views: data.views.filter((view) => toReportView(view) !== null), canPublish: data.can_publish } : null;
  } catch {
    return null;
  }
}

export const publishSharedView = (body: SharedViewBody, key: string) =>
  apiClient.POST("/api/v1/reporting/shared-views", { headers: { ...writeHeaders(), "Idempotency-Key": key }, body });

export const updateSharedView = (view: SharedView, body: SharedViewBody) =>
  apiClient.PUT("/api/v1/reporting/shared-views/{id}", { params: { path: { id: view.id } }, headers: { ...writeHeaders(), "If-Match": String(view.version) }, body });

export const retireSharedView = (view: SharedView, key: string) =>
  apiClient.POST("/api/v1/reporting/shared-views/{id}/retire", { params: { path: { id: view.id } }, headers: { ...writeHeaders(), "Idempotency-Key": key, "If-Match": String(view.version) } });

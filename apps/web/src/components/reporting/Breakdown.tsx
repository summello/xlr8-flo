import { useEffect, useId, useState } from "react";
import { apiClient } from "../../api/client";
import type { components } from "../../api/generated/schema";
import { formatDateTime } from "../../lib/format";
import HelpTip from "../help/HelpTip";
import { failure } from "../projects/api";
import Tag from "../tags/Tag";
import { filterQuery, type Dimension, type FilterQuery } from "./filters";
import { writeView, type Target, type View } from "./model";
import { Amounts } from "./NodeTables";
import PanelError from "./PanelError";
import { referenceOf } from "../../lib/support";

type Read = components["schemas"]["BreakdownRead"];

/** One tag of one group per row, as served. Rows may overlap, so nothing is ever summed (D-64). */
export default function Breakdown({ target, view, dimensions, navigate }: {
  target: Exclude<Target, { kind: "project" }>; view: View; dimensions: Dimension[]; navigate: (href: string) => void;
}) {
  const id = useId();
  const kind = target.kind, unit = target.kind === "unit" ? target.id : undefined, by = view.by;
  const [result, setResult] = useState<{ key: string; data?: Read; error?: string; reference?: string | null; absent?: boolean } | null>(null);
  const [attempt, setAttempt] = useState(0);
  const filterKey = JSON.stringify(filterQuery(target, view));
  const key = `${kind}|${unit}|${by}|${filterKey}|${attempt}`;
  useEffect(() => {
    if (!by) return;
    let live = true;
    const query = { group_id: by, ...(JSON.parse(filterKey) as FilterQuery) };
    const request = kind === "mine"
      ? apiClient.GET("/api/v1/reporting/breakdown/mine", { params: { query } })
      : apiClient.GET("/api/v1/reporting/breakdown", { params: { query: { ...query, ...(unit ? { unit_id: unit } : {}) } } });
    void request.then(({ data, error, response }) => {
      if (!live) return;
      setResult(data ? { key, data } : [403, 404].includes(response.status) ? { key, absent: true } : { key, error: failure(error, "Loading the breakdown"), reference: referenceOf(error) });
    }).catch(() => { if (live) setResult({ key, error: failure(undefined, "Loading the breakdown") }); });
    return () => { live = false; };
  }, [kind, unit, by, filterKey, key]);

  // An answer for an earlier choice is never shown under the current one.
  const shown = result?.key === key ? result : null;
  const data = shown?.data;
  return <section className="dashboard-card reporting-breakdown" aria-labelledby={`${id}-title`} tabIndex={-1}>
    <h2 id={`${id}-title`}>Breakdown by label</h2>
    <div className="reporting-controls"><div>
      <span><label htmlFor={`${id}-by`}>Break down by</label><HelpTip term="report_breakdown" /></span>
      <select id={`${id}-by`} value={by ?? ""} onChange={e => navigate(window.location.pathname + writeView({ ...view, by: e.target.value || undefined }))}>
        <option value="">None</option>
        {dimensions.map(group => <option key={group.id} value={group.id}>{group.name}</option>)}
      </select>
    </div></div>
    <p className="visually-hidden" role="status">{data ? `Breakdown by ${data.group.name} shown, ${data.rows.length} rows.` : ""}</p>
    {by && !shown && <p className="dashboard-loading" role="status">Loading the breakdown…</p>}
    {by && shown?.error && <PanelError message={shown.error} reference={shown.reference} retry={() => setAttempt(n => n + 1)} />}
    {by && shown?.absent && <p>This breakdown is not available.</p>}
    {by && data && <>
      {/* ponytail: unpaged, one row per tag of one group; add cursor/page_size to /breakdown if a group passes 200 tags. */}
      <Amounts title={`By ${data.group.name}`} head="Tag" before={["Top-level projects"]} rows={data.rows.map(row => ({
        id: row.tag_id ?? "none", head: row.swatch ? <><Tag name={row.name} swatch={row.swatch} />{row.retired && " (retired)"}</> : row.name, before: [["Top-level projects", row.trees]], totals: row.totals,
      }))} />
      {data.overlapping && <p>A project with several tags is counted under each; rows may overlap.</p>}
      <p>Sub-projects follow their top-level project's tags. Amounts are by currency, not converted.</p>
      <p>As of {formatDateTime(data.refreshed_at)}</p>
    </>}
  </section>;
}

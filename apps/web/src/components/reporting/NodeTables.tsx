import { useEffect, useState, type MouseEvent, type ReactNode } from "react";
import { apiClient } from "../../api/client";
import type { components } from "../../api/generated/schema";
import { formatDateTime } from "../../lib/format";
import BarChart from "../dashboard/BarChart";
import { failure, label, type ProjectStatus } from "../projects/api";
import StatusPill from "../status/StatusPill";
import Money from "../ui/Money";
import type { FilterQuery } from "./filters";
import { BUCKETS, type Target } from "./model";
import PanelError from "./PanelError";
import { referenceOf } from "../../lib/support";

type Schemas = components["schemas"];
export type Node = Schemas["DrillOrganization"] | Schemas["DrillUnitNode"] | Schemas["DrillProjectNode"];
type Total = Schemas["SummaryCurrency"];
export type Row = { id: string; head: ReactNode; before: [string, ReactNode][]; totals: Total[] };
const ROWS = 50;

export function Link({ href, navigate, children }: { href: string; navigate: (href: string) => void; children: ReactNode }) {
  return <a className="report-link" href={href} onClick={e => { if (!e.metaKey && !e.ctrlKey) { e.preventDefault(); navigate(href); } }}>{children}</a>;
}

/** One `<tr>` per (record, currency); amounts are as served, never summed or converted. */
export function Amounts({ title, head, before, rows, children }: { title: string; head: string; before: string[]; rows: Row[]; children?: ReactNode }) {
  return <div><table className="reporting-table"><caption>{title}</caption>
    <thead><tr><th>{head}</th>{before.map(name => <th key={name}>{name}</th>)}<th>Currency</th>{BUCKETS.map(name => <th key={name}>{label(name)}</th>)}</tr></thead>
    <tbody>{rows.flatMap(row => (row.totals.length ? row.totals : [null]).map(total => <tr key={`${row.id}-${total?.currency}`}>
      <th scope="row">{row.head}</th>
      {row.before.map(([name, value]) => <td key={name} data-label={name}>{value}</td>)}
      {total ? <><td data-label="Currency">{total.currency}</td>{BUCKETS.map(name => <td key={name} data-label={label(name)}><Money value={total[name]} currency={total.currency} /></td>)}</>
        : <td colSpan={BUCKETS.length + 1}>No budget yet</td>}
    </tr>))}</tbody>
  </table>{!rows.length && <p>Nothing to show.</p>}{children}</div>;
}

export default function NodeTables({ target, cursor, filters, navigate, onCursor, onNode, onDenied }: {
  target: Exclude<Target, { kind: "mine" }>; cursor?: string; filters?: FilterQuery; navigate: (href: string) => void; onCursor: (cursor: string | undefined, replace?: boolean) => void;
  onNode: (node: Node) => void; onDenied: (status: 403 | 404) => void;
}) {
  const kind = target.kind, id = target.kind === "organization" ? "" : target.id;
  const [node, setNode] = useState<Node | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reference, setReference] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [childPage, setChildPage] = useState(0);
  const filterKey = JSON.stringify(filters ?? {});
  useEffect(() => {
    let live = true;
    const query = { cursor, page_size: ROWS };
    const filtered = { ...query, ...(JSON.parse(filterKey) as FilterQuery) };
    const request = kind === "unit" ? apiClient.GET("/api/v1/reporting/drill/units/{unit_id}", { params: { path: { unit_id: id }, query: filtered } })
      : kind === "project" ? apiClient.GET("/api/v1/reporting/drill/projects/{project_id}", { params: { path: { project_id: id }, query } })
      : apiClient.GET("/api/v1/reporting/drill", { params: { query: filtered } });
    void request.then(result => {
      if (!live) return;
      setError(null); setReference(null);
      const status = result.response.status;
      if (result.data) { if (cursor) setNotice(null); setNode(result.data); onNode(result.data); }
      else if (status === 403 || (status === 404 && kind !== "organization")) onDenied(status);
      else if (cursor && result.error?.errors?.some(item => item.field === "cursor")) { setNotice("The page list changed. Showing the first page."); onCursor(undefined, true); }
      else { setError(failure(result.error, "Loading the table")); setReference(referenceOf(result.error)); }
    }).catch(() => { if (live) setError(failure(undefined, "Loading the table")); });
    return () => { live = false; };
  }, [kind, id, cursor, filterKey, attempt, onCursor, onNode, onDenied]);

  const unitRow = (unit: Schemas["DrillUnit"]): Row => ({
    id: unit.id,
    head: <><Link href={`/reporting/units/${unit.id}`} navigate={navigate}>{unit.code} {unit.name}</Link>{!unit.active && " Inactive"}</>,
    before: [["Kind", unit.kind === "bu" ? "Business unit" : "Operating unit"]], totals: unit.totals,
  });
  const projectRow = (project: Schemas["DrillProject"]): Row => ({
    id: project.id,
    head: <Link href={`/reporting/projects/${project.id}`} navigate={navigate}>{project.number} {project.name}</Link>,
    before: [["Status", <StatusPill key="status" docType="project" status={project.status as ProjectStatus} />]], totals: project.totals,
  });
  // Focus the panel before a paging button can unmount, so focus never falls to `body`.
  const turn = (next: string | undefined) => (e: MouseEvent<HTMLButtonElement>) => { e.currentTarget.closest("section")?.focus(); onCursor(next); };

  let body: ReactNode = null;
  if (node && "unit" in node) {
    const last = Math.max(0, Math.ceil(node.units.length / ROWS) - 1);
    const first = Math.min(childPage, last) * ROWS;
    body = <>
      <div className="dashboard-card"><Amounts title="Child Units" head="Unit" before={["Kind"]} rows={node.units.slice(first, first + ROWS).map(unitRow)}>
        <p>Child units are reported on their own and are not part of this unit's figures.</p>
        {node.units.length > ROWS && <div className="reporting-stepper">
          <button type="button" onClick={() => setChildPage(Math.max(0, Math.min(childPage, last) - 1))}>Previous units</button>
          <span>Units {first + 1}–{Math.min(first + ROWS, node.units.length)} of {node.units.length}</span>
          <button type="button" onClick={() => setChildPage(Math.min(last, childPage + 1))}>Next units</button>
        </div>}
      </Amounts></div>
      <div className="dashboard-card"><Amounts title="Projects" head="Project" before={["Status"]} rows={node.rows.map(projectRow)} /></div>
    </>;
  } else if (node && "project" in node) {
    body = <>
      <div className="dashboard-card"><Amounts title="This Project" head="Project" before={[]} rows={[{ id: node.project.id, head: `${node.project.number} ${node.project.name}`, before: [], totals: node.own }]} /></div>
      <div className="dashboard-card"><Amounts title="Sub-Projects" head="Project" before={["Status"]} rows={node.rows.map(projectRow)} /></div>
    </>;
  } else if (node) {
    const bars = node.rows.flatMap(unit => unit.totals.map(balance => ({ id: `${unit.id}-${balance.currency}`, name: `${unit.code} ${unit.name}`, balance })));
    body = <>
      {bars.length > 0 && <div className="dashboard-card reporting-plot"><BarChart key={cursor ?? ""} title="Allocated and Actual by Business Unit" description="Allocated and actual amounts for each unit on this page. Patterns and labels identify every bucket; currencies stay separate." caption="Business unit budget data" rows={bars} hidden={["reserved", "committed", "available"]} noun={{ column: "Unit", many: "units" }} /></div>}
      <div className="dashboard-card"><Amounts title="Business Units" head="Unit" before={["Kind"]} rows={node.rows.map(unitRow)}>
        <p>Each business unit counts its own projects. Operating units are separate rows. Amounts are by currency, not converted.</p>
      </Amounts></div>
    </>;
  }
  return <section className="reporting-tables" aria-label="Breakdown" tabIndex={-1}>
    {notice && <p role="status">{notice}</p>}
    {error && <PanelError message={error} reference={reference} retry={() => setAttempt(n => n + 1)} />}
    {!node && !error && <p className="dashboard-loading" role="status">Loading the table…</p>}
    {body}
    {node && <>
      <div className="reporting-stepper">
        {cursor && <button type="button" onClick={turn(undefined)}>First page</button>}
        {node.next_cursor && <button type="button" onClick={turn(node.next_cursor)}>Next page</button>}
      </div>
      <p>As of {formatDateTime(node.refreshed_at)}</p>
    </>}
  </section>;
}

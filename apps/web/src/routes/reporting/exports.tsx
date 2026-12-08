import { CheckCircle, CircleNotch, Clock, Hourglass, WarningCircle, XCircle } from "@phosphor-icons/react";
import { useEffect, useState, type MouseEvent } from "react";
import { apiClient } from "../../api/client";
import type { components } from "../../api/generated/schema";
import HelpTip from "../../components/help/HelpTip";
import { failure } from "../../components/projects/api";
import PanelError from "../../components/reporting/PanelError";
import { saveDownload } from "../../components/reporting/model";
import { writeHeaders } from "../../features/auth/api";
import { formatDateTime } from "../../lib/format";
import "../../styles/projects.css";
import "../../styles/dashboard.css";

type Export = components["schemas"]["ReportExportRead"];

const FORMATS = { html: "HTML", pdf: "PDF", xlsx: "Excel" } as const;
const STATUS = {
  queued: ["Queued", Hourglass],
  running: ["Running", CircleNotch],
  done: ["Ready", CheckCircle],
  failed: ["Failed", WarningCircle],
  cancelled: ["Cancelled", XCircle],
  expired: ["Expired after 7 days", Clock],
} as const;

const report = ({ target }: Export) =>
  target.kind === "organization" ? "Organisation" : `${target.kind === "unit" ? "Unit" : "Project"} ${target.id?.slice(0, 8) ?? ""}`;
const open = (row: Export) => row.status === "queued" || row.status === "running";

export default function ReportExports() {
  const [list, setList] = useState<{ rows: Export[] | null; error: string; load: number }>({ rows: null, error: "", load: 0 });
  const [attempt, setAttempt] = useState(0);
  const [cancelling, setCancelling] = useState<ReadonlySet<string>>(new Set());
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    const failed = (problem?: { detail?: string | null }) => { if (live) setList(held => ({ ...held, error: failure(problem, "Loading your exports"), load: held.load + 1 })); };
    void apiClient.GET("/api/v1/reporting/exports").then(result => {
      if (!result.data) return failed(result.error as { detail?: string | null } | undefined);
      if (live) setList(held => ({ rows: result.data, error: "", load: held.load + 1 }));
    }).catch(() => failed());
    return () => { live = false; };
  }, [attempt]);

  const waiting = list.rows?.some(open) ?? false;
  // ponytail: polling, because the job tick is 15 minutes; push updates only if it ever gets fast.
  useEffect(() => {
    if (!waiting) return;
    const timer = window.setTimeout(() => setAttempt(n => n + 1), 60_000);
    return () => window.clearTimeout(timer);
  }, [waiting, list.load]);

  async function download(row: Export) {
    setError("");
    setNotice("");
    try {
      const result = await apiClient.GET("/api/v1/reporting/exports/{id}/file", { params: { path: { id: row.id } }, parseAs: "blob" });
      if (result.error !== undefined || !result.response.ok) return setError(failure(result.error as { detail?: string | null } | undefined, "Downloading the export"));
      setNotice(`Downloaded ${saveDownload(result.data as unknown as Blob, result.response, row.file_name ?? `report.${row.format}`)}.`);
    } catch {
      setError(failure(undefined, "Downloading the export"));
    }
  }

  async function cancel(row: Export, event: MouseEvent<HTMLButtonElement>) {
    // The button goes away once the cancel lands; the cell keeps the focus.
    const cell = event.currentTarget.closest("td");
    setError("");
    try {
      const result = await apiClient.POST("/api/v1/reporting/exports/{id}/cancel", { params: { path: { id: row.id } }, headers: writeHeaders() });
      if (!result.data) {
        setError(failure(result.error as { detail?: string | null } | undefined, "Cancelling the export"));
        return setAttempt(n => n + 1);
      }
      cell?.focus();
      const changed = result.data;
      if (changed.status === "running") setCancelling(held => new Set(held).add(row.id));
      setList(held => ({ ...held, rows: held.rows?.map(item => item.id === changed.id ? changed : item) ?? null }));
    } catch {
      setError(failure(undefined, "Cancelling the export"));
    }
  }

  const { rows } = list;
  return <div className="dashboard" tabIndex={-1}>
    <p>Background exports start within 15 minutes and are kept for 7 days. <HelpTip term="background_export" /></p>
    <p role="status">{notice}</p>
    {error && <div role="alert"><p>{error}</p></div>}
    {list.error && <PanelError message={list.error} retry={() => setAttempt(n => n + 1)} />}
    {!rows && !list.error && <div className="dashboard-kpi-skeleton" aria-hidden="true" />}
    {rows?.length === 0 && <p>No exports yet. Large reports you run in the background appear here.</p>}
    {!!rows?.length && <table className="reporting-table" aria-label="Your exports">
      <thead><tr>{["Report", "Format", "Requested", "Status", "Actions"].map(head => <th key={head} scope="col">{head}</th>)}</tr></thead>
      <tbody>{rows.map(row => {
        const [text, Icon] = STATUS[row.status];
        const name = `${report(row)} ${FORMATS[row.format]}, requested ${formatDateTime(row.created_at)}`;
        return <tr key={row.id}>
          <th scope="row">{report(row)}</th>
          <td data-label="Format">{FORMATS[row.format]}</td>
          <td data-label="Requested">{formatDateTime(row.created_at)}</td>
          <td data-label="Status">
            <span><Icon aria-hidden="true" weight="regular" /> {text}</span>
            {row.status === "running" && row.progress && <div>{row.progress.message}, {row.progress.current} of {row.progress.total}</div>}
            {row.status === "failed" && row.error && <div>{row.error}</div>}
          </td>
          <td data-label="Actions" tabIndex={-1}>
            {row.status === "done" && <button type="button" aria-label={`Download ${name}`} onClick={() => void download(row)}>Download</button>}
            {open(row) && (cancelling.has(row.id) ? "Cancelling…" : <button type="button" aria-label={`Cancel ${name}`} onClick={event => void cancel(row, event)}>Cancel</button>)}
          </td>
        </tr>;
      })}</tbody>
    </table>}
  </div>;
}

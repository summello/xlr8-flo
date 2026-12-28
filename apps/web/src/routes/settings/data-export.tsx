import { CheckCircle, CircleNotch, Clock, Hourglass, WarningCircle } from "@phosphor-icons/react";
import { useEffect, useState } from "react";
import { apiClient } from "../../api/client";
import type { components } from "../../api/generated/schema";
import { failure, type Problem } from "../../components/requisitions/api";
import { useLoad } from "../../components/requisitions/useLoad";
import { saveDownload } from "../../components/reporting/model";
import ErrorReference from "../../components/ui/ErrorReference";
import { writeHeaders } from "../../features/auth/api";
import { formatDateTime, formatNumber } from "../../lib/format";
import "../../components/admin/email/sending-domain.css";

type Export = components["schemas"]["TenantExportRead"];
type Part = Export["parts"][number];

const DENIED = "You need the organization administrator role to see this page.";
const NO_VENDOR_DETAILS = "You also need permission to view vendor bank and tax details. Contact Support to change your role.";
const STATUS = {
  queued: ["Queued", Hourglass],
  running: ["Running", CircleNotch],
  done: ["Ready", CheckCircle],
  failed: ["Failed", WarningCircle],
  expired: ["Expired after 7 days", Clock],
} as const;
const open = (row: Export) => row.status === "queued" || row.status === "running";
const size = (bytes: number) => `${formatNumber(bytes / 1048576, { maximumFractionDigits: 1 })} MB`;

class Denied extends Error {}

/** The list already loaded, so a plain 403 here is the vendor permission; one with a named cause (such as ended access) keeps its own words. */
const refusal = (status: number, problem: Problem | undefined, action: string) =>
  status === 403 && !problem?.checks?.problem ? NO_VENDOR_DETAILS : failure(problem, action);

export default function DataExport() {
  const [denied, setDenied] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const load = useLoad<Export[]>(async () => {
    const { data, response, error: problem } = await apiClient.GET("/api/v1/organization/export");
    if (response.status === 403 || response.status === 404) { setDenied(true); throw new Denied(DENIED); }
    if (!data) throw new Error(failure(problem as Problem | undefined, "Loading your exports"));
    return data;
  }, []);
  const rows = load.data;
  const waiting = rows?.some(open) ?? false;
  const { reload } = load;
  // ponytail: polling, because the job tick is 15 minutes; push updates only if it ever gets fast.
  useEffect(() => {
    if (!waiting) return;
    const timer = window.setInterval(reload, 60_000); // keeps polling after a failed refresh
    return () => window.clearInterval(timer);
  }, [waiting, reload]);

  async function request() {
    setBusy(true); setError(""); setNotice("");
    try {
      const { data, response, error: problem } = await apiClient.POST("/api/v1/organization/export", { headers: writeHeaders() });
      if (!data) setError(refusal(response.status, problem as Problem | undefined, "Requesting the export"));
      else { setNotice("Export requested. It starts within 15 minutes and you will be notified when it is ready."); reload(); }
    } catch {
      setError("Requesting the export failed. Check your connection and try again.");
    } finally { setBusy(false); }
  }

  async function download(row: Export, part: Part) {
    setError(""); setNotice("");
    try {
      const result = await apiClient.GET("/api/v1/organization/export/{id}/parts/{n}", { params: { path: { id: row.id, n: part.n } }, parseAs: "blob" });
      if (result.error !== undefined || !result.response.ok) return setError(refusal(result.response.status, result.error as Problem | undefined, "Downloading the export"));
      setNotice(`Downloaded ${saveDownload(result.data as unknown as Blob, result.response, part.file_name)}.`);
    } catch {
      setError(failure(undefined, "Downloading the export"));
    }
  }

  if (denied) return <div className="sd"><p>{DENIED}</p></div>;
  return <div className="sd">
    <p>Download all of your organization's business data and attachments. The export is complete: it includes fields that only some roles can see, so keep the files private. Files are kept for 7 days.</p>
    <section className="sd-card" aria-labelledby="de-request">
      <h2 id="de-request">Request an Export</h2>
      <p className="sd-muted">Data comes as spreadsheet files (CSV) in one archive, and attachments in further archives of up to 100 MB each. A manifest lists every file with its checksum. Only one export can run at a time.</p>
      <div className="sd-row">
        <button type="button" onClick={() => void request()} aria-busy={busy || undefined} disabled={busy || waiting}>Request Export</button>
      </div>
      <p role="status">{notice}</p>
      {error && <div role="alert"><p>{error}</p></div>}
    </section>
    <section className="sd-card" aria-labelledby="de-list">
      <h2 id="de-list">Your Exports</h2>
      {load.loading && !rows ? <span className="sd-skeleton" role="status" aria-label="Loading your exports" />
        : load.error && !rows ? <p role="alert">We could not load your exports. Nothing was changed. <button type="button" onClick={load.reload}>Try Again</button><ErrorReference /></p>
        : rows?.length === 0 ? <p>No exports yet. Request one above.</p>
        : <table className="sd-table"><caption>Data exports and their files</caption>
          <thead><tr>{["Requested", "Status", "Files"].map(head => <th key={head} scope="col">{head}</th>)}</tr></thead>
          <tbody>{rows?.map(row => {
            const [text, Icon] = STATUS[row.status as keyof typeof STATUS];
            return <tr key={row.id}>
              <th scope="row">{formatDateTime(row.created_at)}</th>
              <td data-label="Status">
                <span><Icon aria-hidden="true" weight="regular" /> {text}</span>
                {row.status === "failed" && row.error && <div>{row.error}</div>}
              </td>
              <td data-label="Files">{row.status === "done"
                ? <ul>{row.parts.map(part => <li key={part.n}>
                  <button type="button" aria-label={`Download ${part.file_name}, ${size(part.size_bytes)}, requested ${formatDateTime(row.created_at)}`} onClick={() => void download(row, part)}>Download {part.file_name}</button> {size(part.size_bytes)}
                </li>)}</ul>
                : open(row) ? "Files appear here when the export is ready." : "No files."}</td>
            </tr>;
          })}</tbody></table>}
    </section>
  </div>;
}

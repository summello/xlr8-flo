import { FileHtml, FilePdf, FileXls } from "@phosphor-icons/react";
import { useRef, useState } from "react";
import { apiClient } from "../../api/client";
import { writeHeaders } from "../../features/auth/api";
import { formatPreferences } from "../../lib/preferences";
import { throttledMessage } from "../../lib/throttled";
import HelpTip from "../help/HelpTip";
import { failure } from "../projects/api";
import { hasFilters } from "./filters";
import { exportQuery, saveDownload, type ExportFormat, type Target, type View } from "./model";
import { Link } from "./NodeTables";
import ErrorReference from "../ui/ErrorReference";

const FORMATS = [["html", "HTML", FileHtml], ["pdf", "PDF", FilePdf], ["xlsx", "Excel", FileXls]] as const;

/** Downloads the report with the filters on screen. Buttons are never disabled, so focus stays put. */
export default function ExportBar({ target, view, navigate }: { target: Exclude<Target, { kind: "mine" }>; view: View; navigate: (href: string) => void }) {
  const [busy, setBusy] = useState<ExportFormat | null>(null);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [tooLarge, setTooLarge] = useState<ExportFormat | null>(null);
  const [queued, setQueued] = useState(false);
  const running = useRef(false);
  const statusLine = useRef<HTMLParagraphElement>(null);

  async function download(format: ExportFormat, label: string) {
    if (running.current) return;
    running.current = true;
    setBusy(format);
    setError("");
    setTooLarge(null);
    setQueued(false);
    setStatus(`Preparing the ${label} export.`);
    try {
      const result = await apiClient.GET("/api/v1/reporting/export", { params: { query: exportQuery(target, view, format, formatPreferences()) }, parseAs: "blob" });
      if (result.error !== undefined || !result.response.ok) {
        setStatus("");
        const problem = result.error as { checks?: Record<string, string> | null; detail?: string | null } | undefined;
        if (problem?.checks?.problem === "export_too_large") setTooLarge(format);
        else setError(throttledMessage(result.response) ?? failure(problem, "Exporting the report"));
        return;
      }
      const filename = saveDownload(result.data as unknown as Blob, result.response, `report.${format}`);
      setStatus(`Downloaded ${filename}.`);
    } catch {
      setStatus("");
      setError(failure(undefined, "Exporting the report"));
    } finally {
      running.current = false;
      setBusy(null);
    }
  }

  async function runInBackground(format: ExportFormat) {
    // P6: a background export takes no filter, so it would run unfiltered (IMP-010).
    if (running.current || hasFilters(view)) return;
    running.current = true;
    setError("");
    try {
      const { unit_id, project_id, ...query } = exportQuery(target, view, format, formatPreferences());
      const result = await apiClient.POST("/api/v1/reporting/exports", { body: { ...query, unit_id, project_id }, headers: writeHeaders() });
      if (!result.data) {
        const problem = result.error as { detail?: string | null } | undefined;
        setError(result.response.status === 409 && problem?.detail ? problem.detail : throttledMessage(result.response) ?? failure(problem, "Queuing the export"));
        return;
      }
      statusLine.current?.focus();
      setTooLarge(null);
      setQueued(true);
      setStatus("Export queued. It starts within 15 minutes.");
    } catch {
      setError(failure(undefined, "Queuing the export"));
    } finally {
      running.current = false;
    }
  }

  return <div className="dashboard-export" role="group" aria-labelledby="report-export-label">
    <span id="report-export-label">Export</span> <HelpTip term="report_export" />
    {FORMATS.map(([format, label, Icon]) => <button key={format} type="button" aria-busy={busy === format || undefined} onClick={() => void download(format, label)}>
      <Icon aria-hidden="true" weight="regular" />{label}
    </button>)}
    <p role="status" ref={statusLine} tabIndex={-1}>{status}</p>
    {queued && <Link href="/reporting/exports" navigate={navigate}>View your exports</Link>}
    {tooLarge && <div role="alert">
      {hasFilters(view)
        ? <p>This filtered report is too large to download now. Background exports do not carry label filters, so narrow the period or the filters, or clear the filters to run the whole report in the background.</p>
        : <>
          <p>This report is too large to download now. Run it in the background and we will notify you when it is ready.</p>
          <button type="button" onClick={() => void runInBackground(tooLarge)}>Run in background</button>
        </>}
    </div>}
    {error && <div role="alert"><p>{error}</p><ErrorReference /></div>}
  </div>;
}

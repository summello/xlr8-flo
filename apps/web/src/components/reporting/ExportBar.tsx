import { FileHtml, FilePdf, FileXls } from "@phosphor-icons/react";
import { useRef, useState } from "react";
import { apiClient } from "../../api/client";
import { formatPreferences } from "../../lib/preferences";
import HelpTip from "../help/HelpTip";
import { failure } from "../projects/api";
import { exportQuery, type ExportFormat, type Target, type View } from "./model";

const FORMATS = [["html", "HTML", FileHtml], ["pdf", "PDF", FilePdf], ["xlsx", "Excel", FileXls]] as const;

/** Downloads the report with the filters on screen. Buttons are never disabled, so focus stays put. */
export default function ExportBar({ target, view }: { target: Target; view: View }) {
  const [busy, setBusy] = useState<ExportFormat | null>(null);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const running = useRef(false);

  async function download(format: ExportFormat, label: string) {
    if (running.current) return;
    running.current = true;
    setBusy(format);
    setError("");
    setStatus(`Preparing the ${label} export.`);
    try {
      const result = await apiClient.GET("/api/v1/reporting/export", { params: { query: exportQuery(target, view, format, formatPreferences()) }, parseAs: "blob" });
      if (result.error !== undefined || !result.response.ok) {
        setStatus("");
        setError(failure(result.error, "Exporting the report"));
        return;
      }
      const filename = /filename="([^"]+)"/.exec(result.response.headers.get("Content-Disposition") ?? "")?.[1] ?? `report.${format}`;
      const url = URL.createObjectURL(result.data as unknown as Blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      document.body.append(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      setStatus(`Downloaded ${filename}.`);
    } catch {
      setStatus("");
      setError(failure(undefined, "Exporting the report"));
    } finally {
      running.current = false;
      setBusy(null);
    }
  }

  return <div className="dashboard-export" role="group" aria-labelledby="report-export-label">
    <span id="report-export-label">Export</span> <HelpTip term="report_export" />
    {FORMATS.map(([format, label, Icon]) => <button key={format} type="button" aria-busy={busy === format || undefined} onClick={() => void download(format, label)}>
      <Icon aria-hidden="true" weight="regular" />{label}
    </button>)}
    <p role="status">{status}</p>
    {error && <div role="alert"><p>{error}</p></div>}
  </div>;
}

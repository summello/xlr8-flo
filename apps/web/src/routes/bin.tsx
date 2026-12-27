import { useEffect, useRef, useState } from "react";
import { apiClient } from "../api/client";
import type { components } from "../api/generated/schema";
import { failure, formatDate, type Problem } from "../components/requisitions/api";
import { useLoad } from "../components/requisitions/useLoad";
import Writable from "../components/shell/Writable";
import ErrorReference from "../components/ui/ErrorReference";
import { writeHeaders } from "../features/auth/api";
import "../styles/requisitions.css";

type Item = components["schemas"]["BinItem"];
type Page = components["schemas"]["BinPage"];

const TYPES = { requisition: "Requisition", project: "Project", workflow_version: "Approval Workflow" } as const;
type Type = keyof typeof TYPES;
const HREF: Record<Type, string> = { requisition: "/requisitions/", project: "/projects/", workflow_version: "/admin/approval-workflows/" };

const named = (row: Item) => row.number ? `${row.number} ${row.title}` : row.workflow_version ? `${row.title} (version ${row.workflow_version})` : row.title;

export default function Bin({ navigate }: { navigate: (href: string) => void }) {
  const [type, setType] = useState<Type | "">("");
  // Cursor-backed pager: pages[i] is the cursor that fetches page i.
  const [pages, setPages] = useState<(string | null)[]>([null]);
  const [busy, setBusy] = useState("");
  const [restored, setRestored] = useState<{ href: string; name: string; retired: boolean } | null>(null);
  const [refused, setRefused] = useState<{ text: string; reference: string | null } | null>(null);
  const toast = useRef<HTMLDivElement>(null);
  const alert = useRef<HTMLDivElement>(null);
  const index = pages.length - 1;
  const load = useLoad<Page & { type: string }>(async () => {
    const { data, error } = await apiClient.GET("/api/v1/bin", { params: { query: { ...(type ? { type } : {}), cursor: pages[index] ?? undefined } } });
    if (!data) throw new Error(failure(error as Problem | undefined, "Loading the Bin"));
    return { ...data, type };
  }, [type, pages]);
  // Another type's rows are not this filter's, not even while its own request fails.
  const data = load.data?.type === type ? load.data : null;

  // The pressed button was disabled while it waited, which dropped the focus.
  useEffect(() => { if (refused) alert.current?.focus(); }, [refused]);

  async function restore(row: Item) {
    setBusy(`${row.id}:${row.workflow_version ?? ""}`); setRefused(null); setRestored(null);
    try {
      const { data: done, error, response } = await apiClient.POST("/api/v1/bin/{type}/{id}/restore", {
        params: { path: { type: row.type, id: row.id } },
        body: { workflow_version: row.workflow_version },
        headers: { ...writeHeaders(), "If-Match": String(row.lock_version) },
      });
      if (!done) {
        setRefused({ text: failure(error as Problem | undefined, "Restoring this draft"), reference: response.headers.get("x-correlation-id") });
        load.reload(); // the row is stale, or already gone
        return;
      }
      setRestored({ href: `${HREF[row.type]}${row.id}`, name: named(row), retired: done.workflow_retired });
      // The same first page has the same key, so it has to be asked for again.
      if (index === 0) load.reload(); else setPages([null]);
      // The row, and its button, are about to go: keep the keyboard somewhere useful.
      window.setTimeout(() => toast.current?.focus());
    } catch {
      setRefused({ text: failure(undefined, "Restoring this draft"), reference: null });
    } finally { setBusy(""); }
  }

  return <section className="req-page" aria-label="Deleted drafts">
    <p>Deleted drafts are kept here and can be restored.</p>
    <div role="search" className="req-filters">
      <label>Type<select aria-label="Type filter" value={type} onChange={e => { setType(e.target.value as Type | ""); setPages([null]); }}>
        <option value="">All types</option>
        {Object.entries(TYPES).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
      </select></label>
    </div>
    <div ref={toast} tabIndex={-1} role="status">
      {restored && <p className="req-toast">
        {restored.name} restored as a draft. <a href={restored.href} onClick={e => { e.preventDefault(); navigate(restored.href); }}>Open the draft</a>
        {restored.retired && " This workflow is still retired."}
      </p>}
    </div>
    {refused && <div ref={alert} tabIndex={-1} role="alert"><p>{refused.text}</p><ErrorReference reference={refused.reference} /></div>}
    {load.error && <div role="alert"><p>{load.error}</p><button type="button" onClick={load.reload}>Try Again</button><ErrorReference /></div>}
    {!data && !load.error ? <div className="req-card req-card-skeleton" aria-busy="true"><p className="req-skeleton" role="status" aria-label="Loading the Bin" /></div>
      : data && data.rows.length === 0 ? <p>{type ? "No deleted drafts of this type." : "The Bin is empty."}</p>
      : data && <table className="req-lines-table req-action-table">
        <caption className="visually-hidden">Deleted drafts</caption>
        <thead><tr>{["Name", "Type", "Deleted by", "Deleted", "Restore"].map(head => <th key={head} scope="col">{head}</th>)}</tr></thead>
        <tbody>{data.rows.map(row => <tr key={`${row.id}:${row.workflow_version ?? ""}`}>
          <td data-label="Name">{named(row)}</td>
          <td data-label="Type">{TYPES[row.type]}</td>
          <td data-label="Deleted by">{row.deleted_by_name ?? "Not recorded"}</td>
          <td data-label="Deleted">{row.deleted_at ? formatDate(row.deleted_at) : "Not recorded"}</td>
          <td><Writable><button type="button" aria-label={`Restore ${named(row)}`} disabled={busy !== ""} onClick={() => void restore(row)}>Restore</button></Writable></td>
        </tr>)}</tbody>
      </table>}
    {data && (index > 0 || data.next_cursor) && <div className="req-pager">
      <button type="button" disabled={index === 0 || load.loading} onClick={() => setPages(p => p.slice(0, -1))}>Previous page</button>
      <button type="button" disabled={!data.next_cursor || load.loading} onClick={() => setPages(p => [...p, data.next_cursor])}>Next page</button>
    </div>}
  </section>;
}

import Writable from "../shell/Writable";
import { UploadSimple } from "@phosphor-icons/react";
import AttachmentItem from "./AttachmentItem";
import { useRef, useState } from "react";
import { apiClient } from "../../api/client";
import { writeHeaders } from "../../features/auth/api";
import { failure, type Attachment } from "./api";
import { useLoad } from "./useLoad";
import { throttledMessage } from "../../lib/throttled";
import ErrorReference from "../ui/ErrorReference";

export default function Attachments({ id, documentType = "requisition", onUploaded }: { id: string | null; documentType?: "requisition" | "purchase_order"; onUploaded?: () => void }) {
  const list = useLoad<Attachment[]>(async () => {
    if (!id) return [];
    const { data, error } = await apiClient.GET("/api/v1/documents/{document_type}/{document_id}/attachments", { params: { path: { document_type: documentType, document_id: id } } });
    if (!data) throw new Error(failure(error, "Loading attachments"));
    return data;
  }, [id]);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const [kept, setKept] = useState<File | null>(null);
  const upload = async (file: File) => {
    if (!id) return;
    setBusy(true); setProblem(null); setKept(null);
    let ok = false;
    try {
      const body = new FormData(); body.set("file", file);
      // No Content-Type: the browser sets the multipart boundary.
      const response = await fetch(`/api/v1/documents/${documentType}/${id}/attachments`, { method: "POST", credentials: "same-origin", headers: writeHeaders(), body });
      if (!response.ok) { const error = await response.json().catch(() => undefined) as { detail?: string } | undefined; setProblem(throttledMessage(response) ?? failure(error, "Uploading the file")); }
      else { ok = true; list.reload(); onUploaded?.(); }
    } catch { setProblem(failure(undefined, "Uploading the file")); }
    // A refused upload keeps the chosen file, so the person can retry without picking it again.
    if (ok) { if (input.current) input.current.value = ""; } else setKept(file);
    setBusy(false);
  };
  return <section className="req-card" aria-labelledby="attachments-title">
    <header className="req-card-head"><h2 id="attachments-title">Attachments</h2></header>
    {!id ? <p>Save the draft to attach files</p> : <>
      <Writable><><input ref={input} type="file" className="visually-hidden" tabIndex={-1} aria-label="Choose a file to upload" onChange={e => { const f = e.target.files?.[0]; if (f) void upload(f); }} />
      <button type="button" aria-busy={busy || undefined} onClick={() => input.current?.click()}><UploadSimple aria-hidden="true" weight="regular" />{busy ? "Uploading" : "Upload file"}</button></></Writable>
      {problem && <p role="alert" className="field-error">{problem}</p>}
      {kept && !busy && <Writable><button type="button" onClick={() => void upload(kept)}>Try {kept.name} again</button></Writable>}
      {list.error ? <div role="alert"><p>{list.error}</p><button type="button" onClick={list.reload}>Try again</button><ErrorReference /></div> :
        list.loading && !list.data ? <p className="req-skeleton req-skeleton-short" role="status" aria-label="Loading files" /> :
        (list.data ?? []).length === 0 ? <p>No files yet. Quotes and drawings help the approver. Each file is scanned before anyone can open it.</p> :
        <><ul className="req-files" aria-busy={list.loading || undefined}>{(list.data ?? []).map(file => <AttachmentItem key={file.id} file={file} />)}</ul>{list.loading && <p role="status" className="req-refreshing">Refreshing files…</p>}</>}
    </>}
  </section>;
}

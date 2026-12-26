import { useRef, useState } from "react";

import { apiClient } from "../../api/client";
import type { components } from "../../api/generated/schema";
import { failure, type Problem } from "../../components/requisitions/api";
import { useLoad } from "../../components/requisitions/useLoad";
import ErrorReference from "../../components/ui/ErrorReference";
import { formatDate, formatDateTime } from "../../lib/format";
import { writeHeaders } from "../auth/api";
import { Confirm } from "../../components/ui/StepUp";
import "./assistants.css";

type Own = components["schemas"]["OwnAssistants"];
type Row = Own["connections"][number];

/** ai-assistants.md 2: absent while the product switch is off, and for most people while their organization's is. */
export default function AssistantsCard({ navigate }: { navigate: (href: string) => void }) {
  const [asking, setAsking] = useState<Row | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);
  const load = useLoad<Own | "absent">(async () => {
    const { data, response, error: problem } = await apiClient.GET("/api/v1/auth/assistants");
    if (response.status === 404) return "absent";
    if (!data) throw new Error(failure(problem as Problem | undefined, "Loading your assistants"));
    return data;
  }, []);
  const own = load.data === "absent" ? null : load.data;
  if (load.data === "absent" || (own && !own.enabled && !own.can_manage) || (!own && !load.error)) return null;

  const address = `${window.location.origin}/api/v1/mcp`;

  async function disconnect(row: Row) {
    setAsking(null); setError(""); setNotice("");
    try {
      const { response, error: problem } = await apiClient.DELETE("/api/v1/auth/assistants/{id}", { params: { path: { id: row.id } }, headers: writeHeaders() });
      if (!response.ok) { setError(`Nothing was changed. ${failure(problem as Problem | undefined, "Disconnecting")}`); return; }
    } catch {
      setError(`Nothing was changed. ${failure(undefined, "Disconnecting")}`);
      return;
    }
    setNotice(`${row.client_name} disconnected.`);
    heading.current?.focus();
    load.reload();
  }

  async function copy() {
    try { await navigator.clipboard.writeText(address); setNotice("Copied."); }
    catch { setNotice("Copy did not complete. Select the address and copy it."); }
  }

  return <section className="assistant-card" aria-labelledby="assistants-heading">
    <h2 id="assistants-heading" ref={heading} tabIndex={-1}>Connected Assistants</h2>
    {!own ? <div role="alert"><p>We could not load your assistants. Nothing was changed.</p><button type="button" onClick={load.reload}>Try Again</button><ErrorReference /></div> : <>
      {own.can_manage && <a href="/settings/ai-assistants" onClick={event => { event.preventDefault(); navigate("/settings/ai-assistants"); }}>Manage AI Assistants</a>}
      {own.enabled && (own.connections.length === 0 ? <>
        <p>No assistants connected. Start from your AI assistant and enter this address:</p>
        <p><code className="assistant-address">{address}</code></p>
        <div><button type="button" onClick={() => void copy()}>Copy</button></div>
      </> : <ul className="assistant-list">
        {own.connections.map(row => <li key={row.id}>
          <div>
            <strong>{row.client_name}</strong>
            <p className="assistant-muted">{row.client_host}</p>
            <p className="assistant-muted">Connected {formatDate(row.created_at)} · {row.last_used_at ? `Last used ${formatDateTime(row.last_used_at)}` : "Not used yet"}</p>
          </div>
          <button type="button" aria-label={`Disconnect ${row.client_name}`} onClick={() => setAsking(row)}>Disconnect</button>
        </li>)}
      </ul>)}
      <p role="status">{notice}</p>
      {error && <p role="alert">{error}<ErrorReference /></p>}
    </>}
    {asking && <Confirm title={`Disconnect ${asking.client_name}?`} body="It can no longer read anything from XLR8 FLO." confirm="Disconnect" onClose={() => setAsking(null)} onConfirm={() => void disconnect(asking)} />}
  </section>;
}

import { useRef, useState } from "react";

import { apiClient } from "../../api/client";
import type { components } from "../../api/generated/schema";
import { failure, type Problem } from "../../components/requisitions/api";
import { useLoad } from "../../components/requisitions/useLoad";
import ErrorReference from "../../components/ui/ErrorReference";
import { writeHeaders } from "../../features/auth/api";
import { Confirm, needsStepUp, StepUp } from "../../components/ui/StepUp";
import "../../features/assistants/assistants.css";
import { formatDate, formatDateTime } from "../../lib/format";
import "../../components/admin/email/sending-domain.css";

type Listing = components["schemas"]["OrganizationAssistants"];
type Row = Listing["connections"][number];

const DENIED = "You need the organization administrator role to see this page.";
const ABSENT = "AI assistants are not available yet.";

export default function AiAssistants() {
  const [asking, setAsking] = useState<Row | "off" | null>(null);
  const [busy, setBusy] = useState(false);
  const [stale, setStale] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);
  const load = useLoad<Listing | "denied" | "absent">(async () => {
    const { data, response, error: problem } = await apiClient.GET("/api/v1/organization/ai-assistants");
    if (response.status === 403) return "denied";
    if (response.status === 404) return "absent"; // the product switch is off for everyone
    if (!data) throw new Error(failure(problem as Problem | undefined, "Loading AI assistants"));
    return data;
  }, []);

  if (load.data === "denied" || load.data === "absent") return <div className="sd"><p>{load.data === "denied" ? DENIED : ABSENT}</p></div>;
  const listing = load.data;

  async function turn(enabled: boolean) {
    setAsking(null); setBusy(true); setError(""); setNotice(""); setStale(false);
    try {
      const { data, response, error: problem } = await apiClient.PUT("/api/v1/organization/ai-assistants", { body: { enabled }, headers: writeHeaders() });
      if (data) { setNotice(enabled ? "AI assistants are on." : "AI assistants are off."); load.reload(); }
      else if (needsStepUp(response)) setStale(true);
      else setError(`Nothing was changed. ${failure(problem as Problem | undefined, "Saving the setting")}`);
    } catch {
      setError(`Nothing was changed. ${failure(undefined, "Saving the setting")}`);
    } finally { setBusy(false); }
  }

  async function disconnect(row: Row) {
    setAsking(null); setError(""); setNotice("");
    try {
      const { response, error: problem } = await apiClient.DELETE("/api/v1/organization/ai-assistants/{id}", { params: { path: { id: row.id } }, headers: writeHeaders() });
      if (!response.ok) { setError(`Nothing was changed. ${failure(problem as Problem | undefined, "Disconnecting")}`); return; }
    } catch {
      setError(`Nothing was changed. ${failure(undefined, "Disconnecting")}`);
      return;
    }
    setNotice(`${row.client_name} disconnected.`);
    heading.current?.focus();
    load.reload();
  }

  const count = listing?.connections.length ?? 0;
  return <div className="sd">
    {!listing ? load.loading ? <span className="sd-skeleton" role="status" aria-label="Loading AI assistants" />
      : <p role="alert">We could not load AI assistants. Nothing was changed. <button type="button" onClick={load.reload}>Try Again</button><ErrorReference /></p>
      : <>
        <section className="assistant-card" aria-labelledby="ai-switch">
          <h2 id="ai-switch">Access</h2>
          <label><input type="checkbox" checked={listing.enabled} aria-disabled={busy || undefined} aria-describedby="ai-switch-help"
            onChange={event => { if (busy) return; if (event.target.checked) void turn(true); else setAsking("off"); }} /> Let people connect AI assistants</label>
          <p id="ai-switch-help" className="assistant-muted">People can connect their own assistant to read what they can already see here. It cannot change anything.</p>
          {stale && <StepUp className="assistant-card" />}
        </section>
        <section className="assistant-card" aria-labelledby="ai-connections">
          <h2 id="ai-connections" ref={heading} tabIndex={-1}>Connections</h2>
          {count === 0 ? <p>Nobody has connected an assistant.</p> : <table className="sd-table">
            <caption>Connected assistants</caption>
            <thead><tr>{["Person", "Assistant", "Website", "Connected", "Last Used", "Action"].map(head => <th key={head} scope="col">{head}</th>)}</tr></thead>
            <tbody>{listing.connections.map(row => <tr key={row.id}>
              <th scope="row">{row.person}</th>
              <td data-label="Assistant">{row.client_name}</td>
              <td data-label="Website">{row.client_host}</td>
              <td data-label="Connected">{formatDate(row.created_at)}</td>
              <td data-label="Last Used">{row.last_used_at ? formatDateTime(row.last_used_at) : "Not used yet"}</td>
              <td data-label="Action"><button type="button" aria-label={`Disconnect ${row.client_name} for ${row.person}`} onClick={() => setAsking(row)}>Disconnect</button></td>
            </tr>)}</tbody>
          </table>}
        </section>
        <p role="status">{notice}</p>
        {error && <p role="alert">{error}<ErrorReference /></p>}
      </>}
    {asking === "off" ? <Confirm title="Switch off AI assistants?" body={`${count} ${count === 1 ? "connection ends" : "connections end"} now. People will have to connect again if you switch it back on.`} confirm="Switch Off" onClose={() => setAsking(null)} onConfirm={() => void turn(false)} />
      : asking && <Confirm title={`Disconnect ${asking.client_name}?`} body="It can no longer read anything from XLR8 FLO." confirm="Disconnect" onClose={() => setAsking(null)} onConfirm={() => void disconnect(asking)} />}
  </div>;
}
